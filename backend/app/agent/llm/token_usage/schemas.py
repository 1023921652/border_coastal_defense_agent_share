"""token 用量 DTO 与端点组装（全局汇总从模型数据派生，不落数据库）。

三粒度：day（近 14 天）/ month（近 12 个自然月）/ year（全部年份），
月/年由 token_usages 日行经 DATE_FORMAT 分组派生，Python 侧补零桶。

叠加关系（个人/企业共用；企业先把多用户增量合并为单份）：
- totals / today = DB 全量 / 当日 + pending（未 flush 内存增量）
- series = DB 窗口行 + pending 按 period 切片；窗口外的 pending 只进 totals

脏数据防御：两个 build 函数逐层 try/except，任一环损坏 →
全 0 + updated_at=None，绝不 500（照抄 auth.py 偏好读取的降级风格）。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, Literal, Optional, Sequence

from pydantic import BaseModel

from app.agent.llm.token_usage.merging import (
    _TOTAL_KEYS,
    _as_dict,
    _safe_int,
    merge_increment,
)
from app.core.time import attach_bj_tz, fmt_bj_iso

logger = logging.getLogger("token_usage")

Granularity = Literal["day", "month", "year"]

DAY_WINDOW = 14
MONTH_WINDOW = 12

# 粒度 → pending 增量日期串的 period 切片长度
_PERIOD_SLICE = {"day": 10, "month": 7, "year": 4}


class UsageTotals(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    requests: int = 0


class PeriodUsage(UsageTotals):
    period: str = ""


class ModelUsageOut(BaseModel):
    model: str
    totals: UsageTotals = UsageTotals()
    today: UsageTotals = UsageTotals()
    series: list[PeriodUsage] = []
    last_used_at: Optional[str] = None


class TokenUsageOut(BaseModel):
    granularity: str = "day"
    total: UsageTotals = UsageTotals()          # = Σ 各模型 totals（派生）
    today: UsageTotals = UsageTotals()          # = Σ 各模型 today（派生）
    current_period: UsageTotals = UsageTotals() # = series 末桶（本日/本月/本年）
    series: list[PeriodUsage] = []              # = Σ 各模型按周期聚合（补零）
    models: list[ModelUsageOut] = []            # totals.total_tokens 降序
    updated_at: Optional[str] = None


class TopUserUsage(BaseModel):
    user_id: int
    username: str
    total_tokens: int = 0
    requests: int = 0
    last_used_at: Optional[str] = None


class EnterpriseTokenUsageOut(BaseModel):
    granularity: str = "day"
    total: UsageTotals = UsageTotals()
    current_period: UsageTotals = UsageTotals()
    series: list[PeriodUsage] = []
    models: list[ModelUsageOut] = []
    top_users: list[TopUserUsage] = []          # 不叠 pending（用户名需 DB join，≤flush 滞后）
    user_count: int = 0
    updated_at: Optional[str] = None


# ============ 内部工具 ============
def _sums_from_row(row: Any, start: int = 1) -> dict[str, int]:
    """从 DB Row 提取四计数（label 顺序：input/output/total/requests）。"""
    return {
        "input_tokens": max(0, _safe_int(row[start])),
        "output_tokens": max(0, _safe_int(row[start + 1])),
        "total_tokens": max(0, _safe_int(row[start + 2])),
        "requests": max(0, _safe_int(row[start + 3])),
    }


def _add_into(acc: dict[str, int], inc: dict[str, int]) -> None:
    for k in _TOTAL_KEYS:
        acc[k] = acc.get(k, 0) + max(0, _safe_int(inc.get(k)))


def _fmt_dt(v: Any) -> Optional[str]:
    """DB naive datetime → 'YYYY-MM-DD HH:MM:SS+08:00'（前端 fmtUpdated 兼容）。"""
    if isinstance(v, datetime):
        return fmt_bj_iso(attach_bj_tz(v))
    return v if isinstance(v, str) and v else None


def _period_buckets(granularity: str, today: date, db_periods: set[str]) -> list[str]:
    """生成完整 period 桶序列（升序，末桶 = 当前周期）。"""
    if granularity == "day":
        return [
            (today - timedelta(days=i)).isoformat()
            for i in range(DAY_WINDOW - 1, -1, -1)
        ]
    if granularity == "month":
        y, m = today.year, today.month
        out: list[str] = []
        for _ in range(MONTH_WINDOW):
            out.append(f"{y:04d}-{m:02d}")
            m -= 1
            if m == 0:
                m, y = 12, y - 1
        return list(reversed(out))
    # year：DB 最早年份 → 当前年（不补未来）
    years = sorted({int(p[:4]) for p in db_periods if len(p) == 4 and p[:4].isdigit()})
    start = years[0] if years else today.year
    return [str(y) for y in range(start, today.year + 1)]


def _expand_pending(
    pending: dict[str, dict], granularity: str, today: date
) -> tuple[
    dict[str, dict[str, dict[str, int]]],
    dict[str, dict[str, int]],
    dict[str, dict[str, int]],
    dict[str, str],
]:
    """pending 增量展开为四份视图：series 桶 / 模型全量 / 当日 / last_used_at。

    totals 不能从 series 桶派生——day 粒度下窗口外的 pending 日增量
    仍须计入 totals，故单独累一份全量。
    """
    sl = _PERIOD_SLICE.get(granularity, 10)
    today_iso = today.isoformat()
    series: dict[str, dict[str, dict[str, int]]] = {}
    totals: dict[str, dict[str, int]] = {}
    today_cnt: dict[str, dict[str, int]] = {}
    last_used: dict[str, str] = {}
    for model_raw, mv_raw in _as_dict(pending).items():
        model = str(model_raw)
        mv = _as_dict(mv_raw)
        for d, dv_raw in _as_dict(mv.get("days")).items():
            dv = _as_dict(dv_raw)
            _add_into(series.setdefault(model, {}).setdefault(str(d)[:sl], {}), dv)
            _add_into(totals.setdefault(model, {}), dv)
            if str(d) == today_iso:
                _add_into(today_cnt.setdefault(model, {}), dv)
        lu = mv.get("last_used_at")
        if lu:
            last_used[model] = max(last_used.get(model, ""), str(lu))
    return series, totals, today_cnt, last_used


def build_token_usage_out(
    *,
    totals_rows: Sequence[Any],
    series_rows: Sequence[Any],
    today_rows: Sequence[Any],
    pending: Optional[dict[str, dict]],
    granularity: str,
    today: date,
) -> TokenUsageOut:
    """个人端点组装：DB 三查询结果 + 内存 pending 增量 → TokenUsageOut。永不抛。"""
    try:
        g = granularity if granularity in _PERIOD_SLICE else "day"

        # 1. DB series 行 → 按模型按 period 累计（窗口数据，兼作 year 起始年探测）
        models_acc: dict[str, dict[str, dict[str, int]]] = {}
        db_periods: set[str] = set()
        for row in series_rows:
            model, period = str(row[0]), str(row[1])
            db_periods.add(period)
            _add_into(
                models_acc.setdefault(model, {}).setdefault(period, {}),
                _sums_from_row(row, 2),
            )

        # 2. pending 展开为四份视图，series 份叠进 models_acc
        pend_series, pend_totals, pend_today, pend_last = _expand_pending(
            pending or {}, g, today
        )
        for model, buckets in pend_series.items():
            acc = models_acc.setdefault(model, {})
            for p, cnt in buckets.items():
                _add_into(acc.setdefault(p, {}), cnt)

        bucket_list = _period_buckets(g, today, db_periods)

        # 3. DB totals / today / last_used / updated_at
        db_totals: dict[str, dict[str, int]] = {}
        last_used: dict[str, str] = {}
        updated_max: Optional[str] = None
        for row in totals_rows:
            model = str(row[0])
            db_totals[model] = _sums_from_row(row, 1)
            lu = _fmt_dt(row[5])
            if lu:
                last_used[model] = max(last_used.get(model, ""), lu)
            upd = _fmt_dt(row[6])
            if upd and (updated_max is None or upd > updated_max):
                updated_max = upd
        db_today: dict[str, dict[str, int]] = {
            str(r[0]): _sums_from_row(r, 1) for r in today_rows
        }

        # 4. 模型级组装 → 全局汇总
        total = UsageTotals()
        today_sum = UsageTotals()
        global_buckets: dict[str, dict[str, int]] = {b: {} for b in bucket_list}
        model_outs: list[ModelUsageOut] = []

        for model in set(db_totals) | set(pend_totals) | set(models_acc):
            m_total = dict(db_totals.get(model, {}))
            _add_into(m_total, pend_totals.get(model, {}))
            m_today = dict(db_today.get(model, {}))
            _add_into(m_today, pend_today.get(model, {}))
            m_series = [
                PeriodUsage(period=b, **models_acc.get(model, {}).get(b, {}))
                for b in bucket_list
            ]
            m_last = max(last_used.get(model, ""), pend_last.get(model, ""))
            mo = ModelUsageOut(
                model=model,
                totals=UsageTotals(**{k: m_total.get(k, 0) for k in _TOTAL_KEYS}),
                today=UsageTotals(**{k: m_today.get(k, 0) for k in _TOTAL_KEYS}),
                series=m_series,
                last_used_at=m_last or None,
            )
            model_outs.append(mo)
            for k in _TOTAL_KEYS:
                setattr(total, k, getattr(total, k) + getattr(mo.totals, k))
                setattr(today_sum, k, getattr(today_sum, k) + getattr(mo.today, k))
            for b in bucket_list:
                _add_into(global_buckets[b], models_acc.get(model, {}).get(b, {}))

        model_outs.sort(key=lambda m: m.totals.total_tokens, reverse=True)
        series = [PeriodUsage(period=b, **global_buckets[b]) for b in bucket_list]
        return TokenUsageOut(
            granularity=g,
            total=total,
            today=today_sum,
            current_period=series[-1] if series else UsageTotals(),
            series=series,
            models=model_outs,
            updated_at=updated_max,
        )
    except Exception:
        logger.exception("[token-usage] build TokenUsageOut failed, return zeros")
        return TokenUsageOut(granularity=granularity)


def build_enterprise_token_usage_out(
    *,
    totals_rows: Sequence[Any],
    series_rows: Sequence[Any],
    top_users_rows: Sequence[Any],
    user_count: int,
    pending_by_user: dict[int, dict[str, dict]],
    granularity: str,
    today: date,
) -> EnterpriseTokenUsageOut:
    """企业端点组装：多用户增量先按模型/日合并，再走与个人相同的叠加逻辑。"""
    try:
        merged_pending: dict[str, dict] = {}
        for _uid, inc in _as_dict(pending_by_user).items():
            merge_increment(merged_pending, _as_dict(inc))

        personal = build_token_usage_out(
            totals_rows=totals_rows,
            series_rows=series_rows,
            today_rows=[],
            pending=merged_pending,
            granularity=granularity,
            today=today,
        )
        top_users = [
            TopUserUsage(
                user_id=_safe_int(r[0]),
                username=str(r[1] or ""),
                total_tokens=max(0, _safe_int(r[2])),
                requests=max(0, _safe_int(r[3])),
                last_used_at=_fmt_dt(r[4]),
            )
            for r in top_users_rows
        ]
        return EnterpriseTokenUsageOut(
            granularity=personal.granularity,
            total=personal.total,
            current_period=personal.current_period,
            series=personal.series,
            models=personal.models,
            top_users=top_users,
            user_count=max(0, _safe_int(user_count)),
            updated_at=personal.updated_at,
        )
    except Exception:
        logger.exception(
            "[token-usage] build EnterpriseTokenUsageOut failed, return zeros"
        )
        return EnterpriseTokenUsageOut(granularity=granularity)
