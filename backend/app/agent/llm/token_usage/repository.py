"""token 用量 MySQL DAO（token_usages 表唯一读写点）。

写路径：INSERT ... ON DUPLICATE KEY UPDATE 原子累加——多 pod 并发 flush
同一行无需 FOR UPDATE 行锁（对比旧 auth_users JSON 列的读改写范式），
天然幂等合并。两个 MySQL 陷阱：
- 计数列必须 SIGNED BIGINT：ODKU 里两 UNSIGNED 相加即使结果未溢界也报错
- last_used_at 的 GREATEST 遇 NULL 返 NULL → COALESCE(表列, inserted) 包裹

读路径：个人（eid+uid）与企业级（uid=None）共用同一组函数，
全部 WHERE 带租户隔离；DATE_FORMAT 的 fmt 白名单值经 literal() 内联
（绑定参数在 SELECT 与 GROUP BY 两处会展开为不同占位符，
MySQL 8 ONLY_FULL_GROUP_BY 直接报错）。

探活注意：auth_users 无 enterprise_id 列（用户经 auth_enterprise_members
关联企业），租户归属校验走 membership 表 EXISTS。
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Optional, Sequence

from sqlalchemy import BigInteger, and_, delete, func, literal, select
from sqlalchemy.dialects.mysql import insert as mysql_insert

from app.agent.llm.token_usage.merging import _as_dict, _safe_int
from app.agent.llm.token_usage.models import TokenUsage
from app.auth.models import AuthEnterpriseMember, AuthUser
from app.db.mysql.session import async_session_factory

logger = logging.getLogger("token_usage")


def _to_date(d: Any) -> Optional[date]:
    """增量 days key（"YYYY-MM-DD" str）→ date；脏值返 None 跳过该日。"""
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    try:
        return date.fromisoformat(str(d))
    except (ValueError, TypeError):
        return None


def _parse_dt(s: Any) -> Optional[datetime]:
    """增量 last_used_at（fmt_bj_iso 字符串）→ naive 北京墙上时间。"""
    if isinstance(s, datetime):
        return s.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(s)).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


async def aflush_user_usage(
    *, enterprise_id: int, user_id: int, inc: dict[str, dict]
) -> int:
    """把内存增量 UPSERT 进 token_usages（探活 + 单事务原子累加）。

    返回写入行数；用户不存在或已不属于该企业（硬删 / 退 enterprise）→
    丢弃增量 + WARN 返 0。SQL 异常向上抛，由 aggregator 决定回滚保留重试。
    """
    # 展开增量：{model: {days: {...}, last_used_at}} → 行列表
    rows: list[dict] = []
    for model, mv_raw in _as_dict(inc).items():
        mv = _as_dict(mv_raw)
        last_dt = _parse_dt(mv.get("last_used_at"))
        for d, dv_raw in _as_dict(mv.get("days")).items():
            sd = _to_date(d)
            if sd is None:
                logger.warning("[token-usage] 跳过非法日期 key: %r", d)
                continue
            dv = _as_dict(dv_raw)
            rows.append({
                "enterprise_id": int(enterprise_id),
                "user_id": int(user_id),
                "stat_date": sd,
                "model_name": str(model)[:128],
                "input_tokens": max(0, _safe_int(dv.get("input_tokens"))),
                "output_tokens": max(0, _safe_int(dv.get("output_tokens"))),
                "total_tokens": max(0, _safe_int(dv.get("total_tokens"))),
                "requests": max(0, _safe_int(dv.get("requests"))),
                "last_used_at": last_dt,
            })
    if not rows:
        return 0

    async with async_session_factory() as s:
        async with s.begin():
            alive = (
                await s.execute(
                    select(func.count()).select_from(AuthEnterpriseMember).where(
                        AuthEnterpriseMember.user_id == user_id,
                        AuthEnterpriseMember.enterprise_id == enterprise_id,
                    )
                )
            ).scalar()
            if not alive:
                logger.warning(
                    "[token-usage] user=%s 不属于企业=%s，丢弃增量（%d 行）",
                    user_id, enterprise_id, len(rows),
                )
                return 0
            stmt = mysql_insert(TokenUsage).values(rows)
            stmt = stmt.on_duplicate_key_update(
                input_tokens=TokenUsage.input_tokens + stmt.inserted.input_tokens,
                output_tokens=TokenUsage.output_tokens + stmt.inserted.output_tokens,
                total_tokens=TokenUsage.total_tokens + stmt.inserted.total_tokens,
                requests=TokenUsage.requests + stmt.inserted.requests,
                # COALESCE：旧行 NULL 时 GREATEST(NULL, x) 会返 NULL（MySQL 陷阱）
                last_used_at=func.greatest(
                    func.coalesce(TokenUsage.last_used_at, stmt.inserted.last_used_at),
                    stmt.inserted.last_used_at,
                ),
            )
            await s.execute(stmt)
    return len(rows)


# ==========================================
# 读路径（端点用；uid=None = 企业级聚合）
# ==========================================
def _eid_uid_filter(enterprise_id: int, user_id: Optional[int]):
    conds = [TokenUsage.enterprise_id == enterprise_id]
    if user_id is not None:
        conds.append(TokenUsage.user_id == user_id)
    return conds


def _sum(col: Any) -> Any:
    """SUM + CAST SIGNED：MySQL SUM(BIGINT) 返回 DECIMAL，驱动映射为 Decimal——
    不 cast 会落进 _safe_int 的「非 int 按 0」防御，统计全变 0。"""
    return func.cast(func.sum(col), BigInteger)


async def aget_model_totals(
    enterprise_id: int, user_id: Optional[int] = None
) -> Sequence[Any]:
    """按模型全量累计：(model_name, 四 SUM, MAX(last_used_at), MAX(updated_at))。"""
    async with async_session_factory() as s:
        return (
            (
                await s.execute(
                    select(
                        TokenUsage.model_name,
                        _sum(TokenUsage.input_tokens).label("input_tokens"),
                        _sum(TokenUsage.output_tokens).label("output_tokens"),
                        _sum(TokenUsage.total_tokens).label("total_tokens"),
                        _sum(TokenUsage.requests).label("requests"),
                        func.max(TokenUsage.last_used_at).label("last_used_at"),
                        func.max(TokenUsage.updated_at).label("updated_at"),
                    )
                    .where(*_eid_uid_filter(enterprise_id, user_id))
                    .group_by(TokenUsage.model_name)
                )
            ).fetchall()
        )


async def aget_series(
    enterprise_id: int,
    fmt: str,
    since: Optional[date],
    user_id: Optional[int] = None,
) -> Sequence[Any]:
    """窗口内序列：(model_name, period, 四 SUM)，period = DATE_FORMAT(stat_date, fmt)。

    fmt 必须是调用方白名单值（'%Y-%m-%d' / '%Y-%m' / '%Y'），经 literal()
    内联防 ONLY_FULL_GROUP_BY 占位符分裂。
    """
    period_expr = func.date_format(TokenUsage.stat_date, literal(fmt))
    conds = _eid_uid_filter(enterprise_id, user_id)
    if since is not None:
        conds.append(TokenUsage.stat_date >= since)
    async with async_session_factory() as s:
        return (
            (
                await s.execute(
                    select(
                        TokenUsage.model_name,
                        period_expr.label("period"),
                        _sum(TokenUsage.input_tokens).label("input_tokens"),
                        _sum(TokenUsage.output_tokens).label("output_tokens"),
                        _sum(TokenUsage.total_tokens).label("total_tokens"),
                        _sum(TokenUsage.requests).label("requests"),
                    )
                    .where(*conds)
                    .group_by(TokenUsage.model_name, period_expr)
                )
            ).fetchall()
        )


async def aget_today(
    enterprise_id: int, user_id: int, today: date
) -> Sequence[Any]:
    """当日按模型：(model_name, 四 SUM)。命中 UK 前缀 (eid, uid, date)。"""
    async with async_session_factory() as s:
        return (
            (
                await s.execute(
                    select(
                        TokenUsage.model_name,
                        _sum(TokenUsage.input_tokens).label("input_tokens"),
                        _sum(TokenUsage.output_tokens).label("output_tokens"),
                        _sum(TokenUsage.total_tokens).label("total_tokens"),
                        _sum(TokenUsage.requests).label("requests"),
                    ).where(
                        TokenUsage.enterprise_id == enterprise_id,
                        TokenUsage.user_id == user_id,
                        TokenUsage.stat_date == today,
                    ).group_by(TokenUsage.model_name)
                )
            ).fetchall()
        )


async def aget_top_users(enterprise_id: int, limit: int = 10) -> Sequence[Any]:
    """企业用户用量排行：(user_id, username, SUM(total_tokens), SUM(requests), MAX(last_used_at))。"""
    async with async_session_factory() as s:
        return (
            (
                await s.execute(
                    select(
                        TokenUsage.user_id,
                        AuthUser.username,
                        _sum(TokenUsage.total_tokens).label("total_tokens"),
                        _sum(TokenUsage.requests).label("requests"),
                        func.max(TokenUsage.last_used_at).label("last_used_at"),
                    )
                    .join(AuthUser, AuthUser.id == TokenUsage.user_id)
                    .where(TokenUsage.enterprise_id == enterprise_id)
                    .group_by(TokenUsage.user_id, AuthUser.username)
                    .order_by(_sum(TokenUsage.total_tokens).desc())
                    .limit(limit)
                )
            ).fetchall()
        )


async def aget_user_count(enterprise_id: int) -> int:
    """企业内有用量记录的用户数（COUNT DISTINCT user_id）。"""
    async with async_session_factory() as s:
        return int(
            (
                await s.execute(
                    select(func.count(func.distinct(TokenUsage.user_id))).where(
                        TokenUsage.enterprise_id == enterprise_id
                    )
                )
            ).scalar()
            or 0
        )


async def adelete_orphans(*, batch: int = 1000, max_rounds: int = 100) -> int:
    """清理孤儿行：user 已不在该企业（含硬删）。返回删除总数，永不抛由调用方兜底。

    MySQL 不支持 DELETE ... JOIN ... LIMIT → 先 SELECT id LIMIT 再 DELETE IN，
    同事务内推进保证收敛；max_rounds 防御性上限。
    """
    total = 0
    for _ in range(max_rounds):
        async with async_session_factory() as s:
            async with s.begin():
                ids = [
                    r[0]
                    for r in (
                        await s.execute(
                            select(TokenUsage.id)
                            .outerjoin(
                                AuthEnterpriseMember,
                                and_(
                                    AuthEnterpriseMember.user_id == TokenUsage.user_id,
                                    AuthEnterpriseMember.enterprise_id
                                    == TokenUsage.enterprise_id,
                                ),
                            )
                            .where(AuthEnterpriseMember.user_id.is_(None))
                            .limit(batch)
                        )
                    ).fetchall()
                ]
                if not ids:
                    return total
                await s.execute(delete(TokenUsage).where(TokenUsage.id.in_(ids)))
        total += len(ids)
    logger.warning("[token-usage] 孤儿 GC 达到轮次上限（%d 轮），下周期继续", max_rounds)
    return total
