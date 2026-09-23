"""态势聚合 @tool：单次调用拿全量数据，供 situation inner agent 调度。

设计：
- 6 个工具各自走聚合 SQL，避免主 agent 通过 route_to_intel_query 串行拼表
- @tool 三态返回：业务失败 ⚠️ / 未找到「未发现…」/ 成功 markdown
- 时间字段统一通过 fmt_beijing 格式化为 +08:00 ISO
- 归属：SITUATION_TOOLS（不是 ALL_COMMON_TOOLS），由 situation inner agent 独占
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from langchain_core.tools import tool

from app.agent.tool._shared.dt_format import fmt_beijing
from app.agent.tool._shared.exceptions import DataAccessError
from app.agent.tool._shared.repository import (
    acompare_targets_period,
    alist_anomaly_targets,
    alist_offline_devices,
    asummary_devices_by_status,
    asummary_targets_by_domain,
    asummary_threats_recent,
)
from app.agent.tool._shared.repository import (
    _clamp_int,
    _validate_domain,
)
from app.core.time import now_bj_naive

logger = logging.getLogger(__name__)


# 域 code → 中文展示名（仅用于 @tool 返回的 markdown，不影响 DB 过滤逻辑）
_DOMAIN_LABEL: dict[str, str] = {
    "vessel": "海域",
    "air": "空域",
    "border": "边域",
}


def _scope_bj(
    domain: Optional[str],
    zone_code: Optional[str],
    *,
    full_when_all: bool = True,
) -> str:
    """构造中文作用域描述。

    - domain=None + zone_code=None → "全域"
    - domain="vessel" + zone_code=None → "海上"
    - domain=None + zone_code="SEA_CORE_01" → "SEA_CORE_01 防区"
    - domain="vessel" + zone_code="SEA_CORE_01" → "海上 SEA_CORE_01 防区"

    参数：
        full_when_all: True 时全域返回"全域"；False 时返回 ""（用于 period_compare
                       这种"全域=表格 3 列分域"场景，避免标题"全域"误导）

    异常处理：
        - domain 非标准值（绕过 _validate_domain 的 caller）→ 返回原值，不抛
        - zone_code 空串/仅空白 → 视为 None（防御性）
    """
    zone_clean = zone_code.strip() if isinstance(zone_code, str) else zone_code
    if domain is None and not zone_clean:
        return "全域" if full_when_all else ""
    parts: list[str] = []
    if domain is not None:
        parts.append(_DOMAIN_LABEL.get(domain, domain))
    if zone_clean:
        parts.append(f"{zone_clean} 防区")
    return " ".join(parts) if parts else ("全域" if full_when_all else "")


def _window_bj(since_hours: Optional[int]) -> str:
    """构造时间窗描述。None → "不限时间"；int → "近 N 小时"。"""
    return f"近 {since_hours} 小时" if since_hours else "不限时间"


def _fmt_overall(buckets: dict) -> str:
    """格式化 overall 设备汇总为 markdown 段。"""
    total = buckets.get("total", 0)
    if total == 0:
        return "暂无设备数据"
    online = buckets.get("online", 0)
    offline = buckets.get("offline", 0)
    fault = buckets.get("fault", 0)
    maint = buckets.get("maintenance", 0)
    rate = buckets.get("online_rate", 0)
    return (
        f"- 总数：{total}（在线 {online} / 离线 {offline} / 故障 {fault} / 维护 {maint}）\n"
        f"- 在线率：{rate * 100:.1f}%"
    )

# 输出的是指定域或者指定防区的威胁统计，包含相关的设备状态。未指定时为全域
@tool
async def query_situation_summary(
    domain: Optional[str] = None,
    zone_code: Optional[str] = None,
    since_hours: Optional[int] = None,
) -> str:
    """全域/分域/分防区态势概览（目标总数 + 威胁等级分布 + 设备在线率）。

    适用：「全域态势」「海上目标多少」「X 防区当前情况」等聚合查询。
    一次调用拿到完整态势，**禁止**主 agent 通过 route_to_intel_query 多次拼表。

    参数：
        domain: 可选，vessel（海上）/ air（空中）/ border（陆地）；None=全域
        zone_code: 可选，指定防区编码；None=所有防区
        since_hours: 可选，近 N 小时内**最新观测**的目标分布；None=不限时间。
                     常用值：24（近 1 天）、168（近 7 天）；clamp 到 [1, 720]

    返回：markdown 表格 + 关键指标。
    """
    logger.info(
        "query_situation_summary called: domain=%s zone=%s since_hours=%s",
        domain, zone_code, since_hours,
    )
    try:
        # 参数校验（ValueError / TypeError 抛出由下方 except 捕获转 ⚠️ 字符串）
        _validate_domain(domain)
        since = None
        if since_hours is not None:
            since_hours = _clamp_int(since_hours, low=1, high=720, name="since_hours")
            since = now_bj_naive() - timedelta(hours=since_hours)

        rows = await asummary_targets_by_domain(
            domain=domain, zone_code=zone_code, since=since,
        )
        devices = await asummary_devices_by_status(
            by="overall", domain=domain, zone_code=zone_code,
        )
        if not rows and devices.get("total", 0) == 0:
            scope = _scope_bj(domain, zone_code)
            window = _window_bj(since_hours)
            return f"（暂无态势数据；作用域：{scope}；时间：{window}）"

        now_str = fmt_beijing(now_bj_naive())
        scope = _scope_bj(domain, zone_code)
        window_tag = f" / 近 {since_hours} 小时" if since_hours else ""
        lines = [f"## 态势概览（{scope}，截至 {now_str}{window_tag}）"]

        total_targets = sum(r["total"] for r in rows)
        lines.append(f"\n### 目标总数：{total_targets}")
        if rows:
            lines.append("\n| 域 | 类型 | 总数 | critical | high | medium | low |")
            lines.append("|---|---|---|---|---|---|---|")
            for r in rows:
                lines.append(
                    f"| {r['domain']} | {r['target_type']} | {r['total']} | "
                    f"{r['critical']} | {r['high']} | {r['medium']} | {r['low']} |"
                )

        # 设备段标题同步作用域：domain/zone_code 非空时显示，全域保持"### 设备"避免冗余
        device_scope = _scope_bj(domain, zone_code, full_when_all=False)
        device_title = f"### 设备（{device_scope}）" if device_scope else "### 设备"
        lines.append(f"\n{device_title}")
        lines.append(_fmt_overall(devices))

        # 未评估提示（仅当 unassessed > 0 时显示，避免误导）
        # 业务背景：预评估可能因 timeout/scope 缺失未完成全部目标；
        # inner agent 看到此提示后会向用户解释「部分目标未就绪」而非「目标未评估」
        total_unassessed = sum(r.get("unassessed", 0) for r in rows)
        if total_unassessed > 0:
            lines.append(
                f"\n> ⚠️ 当前作用域内有 {total_unassessed} 个目标未评估威胁等级"
                f"（已尝试自动评估，仍未就绪）"
            )

        return "\n".join(lines)
    except (DataAccessError, ValueError, TypeError) as e:
        return f"⚠️ 态势汇总失败：{type(e).__name__}: {e}"

# 输出结果是每个域总威胁的统计和不同威胁等级统计对比
@tool
async def query_target_count_by_domain(
    since_hours: Optional[int] = None,
) -> str:
    """三域目标数量对比（支持时间窗过滤）。

    适用：「三域各多少目标」「海上 vs 空中目标对比」
         「近 24 小时三域目标对比」「最近 7 天各域目标多少」

    参数：
        since_hours: 可选，近 N 小时内**最新观测**的目标；None=全域全时段。
                     常用值：24（近 1 天）/ 168（近 7 天）；clamp 到 [1, 720]
    """
    logger.info(
        "query_target_count_by_domain called: since_hours=%s", since_hours
    )
    try:
        since = None
        if since_hours is not None:
            since_hours = _clamp_int(
                since_hours, low=1, high=720, name="since_hours"
            )
            since = now_bj_naive() - timedelta(hours=since_hours)

        rows = await asummary_targets_by_domain(since=since)
        if not rows:
            window = _window_bj(since_hours)
            return f"（暂无目标数据；时间：{window}）"

        domain_map: dict[str, dict[str, int]] = {}
        for r in rows:
            domain_map.setdefault(
                r["domain"],
                {"total": 0, "critical": 0, "high": 0, "medium": 0, "low": 0},
            )
            d = domain_map[r["domain"]]
            d["total"] += r["total"]
            d["critical"] += r["critical"]
            d["high"] += r["high"]
            d["medium"] += r["medium"]
            d["low"] += r["low"]

        window_tag = f"（近 {since_hours} 小时）" if since_hours else ""
        lines = [
            f"## 三域目标数量对比{window_tag}\n",
            "| 域 | 总数 | critical | high | medium | low |",
            "|---|---|---|---|---|---|",
        ]
        for domain in ("vessel", "air", "border"):
            d = domain_map.get(
                domain,
                {"total": 0, "critical": 0, "high": 0, "medium": 0, "low": 0},
            )
            lines.append(
                f"| {domain} | {d['total']} | {d['critical']} | {d['high']} | "
                f"{d['medium']} | {d['low']} |"
            )
        return "\n".join(lines)
    except (DataAccessError, ValueError, TypeError) as e:
        return f"⚠️ 三域统计失败：{type(e).__name__}: {e}"

# 返回指定域，近小时内的异常目标
@tool
async def query_anomaly_targets(
    domain: Optional[str] = None,
    since_hours: int = 24,
) -> str:
    """异常目标清单：返回近 N 小时内被探测系统标记异常特征的目标（defense_targets.anomalies 字段非空）。

    适用场景：
    - 「异常目标」「可疑目标」「潜在威胁」等明显异常措辞
    - 「最近有没有行为异常的目标」「哪些目标需要重点关注」
    - 用户想从海量目标中筛出少数异常个体做下一步分析
    - domain 过滤：用户问「海上异常目标」「空域可疑目标」时按域筛
    - 时间窗：用户问「最近 6 小时」「今日异常目标」时按 since_hours 筛

    不适用场景：
    - 单个目标的详情查询（位置/航迹）→ 用 route_to_intel_query
    - 威胁等级评估（PACT 评分）→ 用 route_to_threat_assessment
    - 全域目标数量对比（统计/汇总）→ 用 query_target_count_by_domain
    - 态势综合概览（目标数 + 威胁分布 + 设备）→ 用 query_situation_summary
    - 「高威胁目标」按威胁等级筛 → 用 query_recent_threats_summary(level=high)

    anomalies 字段含义（探测系统标记，非人工研判）：
    - 航迹异常：航向急变、速度突变、停留超时
    - 身份异常：AIS 关闭、应答机异常、未匹配友方清单
    - 行为异常：禁航区进入、贴近防线、编队行为
    具体异常值由 source_device 的探测算法决定，本工具仅做存在性筛选。

    参数：
        domain: 可选域过滤；vessel（海域）/ air（空域）/ border（边域）；None=三域合并
        since_hours: 时间窗（小时），默认 24（近 1 天），clamp 到 [1, 168]（最多 7 天）
                     超过 168 自动取 168（异常数据增长快，超大窗口 SQL 性能下降）

    返回：markdown 清单（每条含目标 ID / 类型 / 防区 / 威胁等级 / 异常特征 / 探测时间）；
          最多 50 条（LLM 上下文上限），超出会提示缩小时间窗；空结果返「（近 N 小时无异常目标）」。

    后续建议：inner agent 收到清单后，如需某目标的详细分析，
              应建议主 agent 再调 route_to_intel_query 或 route_to_threat_assessment。
    """
    if since_hours > 168:
        since_hours = 168  # clamp 防超大窗口拖垮 SQL
    if since_hours < 1:
        since_hours = 1
    logger.info(
        "query_anomaly_targets called: domain=%s since_h=%s",
        domain, since_hours,
    )
    try:
        targets = await alist_anomaly_targets(domain=domain, since_hours=since_hours)
        if not targets:
            return f"（近 {since_hours} 小时无异常目标；domain={domain}）"

        lines = [
            f"## 异常目标清单（近 {since_hours} 小时，共 {len(targets)} 条）\n"
        ]
        for i, t in enumerate(targets[:50], 1):  # LLM 上下文上限 50 条
            anomalies = ", ".join(t.anomalies) if t.anomalies else ""
            lines.append(f"### {i}. 目标 #{t.id}（track_id={t.track_id}）")
            lines.append(f"- 类型：{t.target_type}（{t.domain}）")
            lines.append(f"- 防区：{t.zone_code or '未关联'}")
            lines.append(f"- 威胁等级：{t.threat_level or '未评估'}")
            lines.append(f"- 异常特征：{anomalies}")
            lines.append(f"- 探测时间：{fmt_beijing(t.detected_at)}\n")
        if len(targets) > 50:
            lines.append(
                f"\n（另有 {len(targets) - 50} 条，请缩小时间窗或防区查询）"
            )
        return "\n".join(lines)
    except DataAccessError as e:
        return f"⚠️ 异常目标查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"

# 近N小时评估过的威胁汇总（按威胁等级和防区双维度），此综合态势agent执行时，默认会进行威胁评估
@tool
async def query_recent_threats_summary(
    since_hours: int = 24,
    level: Optional[str] = None,
) -> str:
    """近 N 小时威胁评估汇总（按等级 + 防区双维度）。

    适用：「最近威胁情况」「今日预警统计」「高威胁目标多少」。

    参数：
        since_hours: 默认 24h，最大 720h（30 天）
        level: 可选 low/medium/high/critical
    """
    if since_hours > 720:
        since_hours = 720
    if since_hours < 1:
        since_hours = 1
    if level is not None and level not in ("low", "medium", "high", "critical"):
        return f"⚠️ level 参数非法（low/medium/high/critical）：{level}"
    logger.info(
        "query_recent_threats_summary called: since_h=%s level=%s",
        since_hours, level,
    )
    try:
        result = await asummary_threats_recent(since_hours=since_hours, level=level)
        if result["total"] == 0:
            return f"（近 {since_hours} 小时无威胁评估记录）"

        lines = [
            f"## 近 {since_hours} 小时威胁评估汇总（共 {result['total']} 条）\n"
        ]

        lines.append("### 按等级分布")
        lines.append("\n| 等级 | 数量 | 平均分 | 最低分 | 最高分 |")
        lines.append("|---|---|---|---|---|")
        order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        for item in sorted(
            result["by_level"], key=lambda x: order.get(x["level"], 99)
        ):
            lines.append(
                f"| {item['level']} | {item['count']} | {item['avg_score']} | "
                f"{item['min_score']} | {item['max_score']} |"
            )

        if result["by_zone"]:
            lines.append("\n### 按防区分布")
            lines.append("\n| 防区 | critical | high | medium | low |")
            lines.append("|---|---|---|---|---|")
            for item in sorted(
                result["by_zone"],
                key=lambda x: -(x.get("critical", 0) + x.get("high", 0)),
            ):
                lines.append(
                    f"| {item['zone_code']} | {item.get('critical', 0)} | "
                    f"{item.get('high', 0)} | {item.get('medium', 0)} | "
                    f"{item.get('low', 0)} |"
                )

        return "\n".join(lines)
    except DataAccessError as e:
        return f"⚠️ 威胁汇总失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"


@tool
async def query_device_fleet_status() -> str:
    """全网设备在线率与故障清单。

    适用：「设备运行状态」「在线率」「故障设备多少」。
    含按类型/防区分桶 + ⚠️ 心跳超时设备清单。
    """
    logger.info("query_device_fleet_status called")
    try:
        overall = await asummary_devices_by_status(by="overall")
        by_type = await asummary_devices_by_status(by="by_type")
        offline = await alist_offline_devices(threshold_minutes=5)

        if overall.get("total", 0) == 0:
            return "（暂无设备数据）"

        lines = ["## 设备运行状态汇总\n"]
        lines.append(_fmt_overall(overall))

        if by_type:
            lines.append("\n### 按类型")
            lines.append("\n| 类型 | 总数 | 在线 | 离线 | 故障 | 维护 |")
            lines.append("|---|---|---|---|---|---|")
            for dtype, stats in sorted(by_type.items()):
                lines.append(
                    f"| {dtype} | {stats.get('total', 0)} | "
                    f"{stats.get('online', 0)} | {stats.get('offline', 0)} | "
                    f"{stats.get('fault', 0)} | {stats.get('maintenance', 0)} |"
                )

        if offline:
            lines.append(f"\n### ⚠️ 心跳超时（{len(offline)} 台）")
            lines.append("\n| device_code | 类型 | 防区 | 失联时长 |")
            lines.append("|---|---|---|---|")
            for d in offline[:20]:
                lines.append(
                    f"| {d['device_code']} | {d['device_type']} | "
                    f"{d['zone_code'] or '未关联'} | {d['offline_minutes']} 分钟 |"
                )
            if len(offline) > 20:
                lines.append(f"\n（另有 {len(offline) - 20} 台失联设备）")

        return "\n".join(lines)
    except DataAccessError as e:
        return f"⚠️ 设备汇总失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"


@tool
async def query_target_period_compare(
    days: int = 1,
    domain: Optional[str] = None,
) -> str:
    """今日 vs 昨日（或近 N 天 vs 上 N 天）目标活动对比。

    时间窗按自然日对齐（非滚动 24h）：
        days=1 → 本期=[今天 00:00, 现在], 上期=[昨天 00:00, 今天 00:00]
        days=N → 本期=[今天 00:00 - (N-1) 天, 现在], 上期=[前 (2N-1) 天 00:00, 前 (N-1) 天 00:00]
        （本期截至当前时刻；上期是完整 N 个自然日，可能比本期长 —— 业务可接受，delta 反映趋势）

    适用：「今日情况 vs 昨天」「近期目标变化趋势」「海上目标今日 vs 昨日」。

    参数：
        days: 窗口天数，默认 1（今日 vs 昨日），clamp 到 [1, 30]
        domain: 可选域过滤（vessel/air/border）；None=三域合并
    """
    logger.info(
        "query_target_period_compare called: days=%s domain=%s", days, domain
    )
    try:
        # 参数校验由 repository 层的 _clamp_int / _validate_domain 处理；
        # ValueError/TypeError 抛到这里 except 捕获转 ⚠️ 字符串
        result = await acompare_targets_period(days=days, domain=domain)
        cur, prev = result["current"], result["previous"]
        # period_compare 场景：domain=None 时表格本身有 vessel/air/border 3 列，
        # 标题不显示作用域；domain 非 None 时显示中文域标签
        domain_tag = f"（仅 {_DOMAIN_LABEL.get(domain, domain)}）" if domain else ""
        lines = [f"## 目标活动对比（{days} 天窗口{domain_tag}）\n"]
        lines.append("| 窗口 | 起点 | 终点 | 总数 | vessel | air | border |")
        lines.append("|---|---|---|---|---|---|---|")
        for label, stats in (("本期", cur), ("上期", prev)):
            bd = stats["by_domain"]
            lines.append(
                f"| {label} | {fmt_beijing(stats['start'])} | "
                f"{fmt_beijing(stats['end'])} | "
                f"{stats['total']} | {bd.get('vessel', 0)} | "
                f"{bd.get('air', 0)} | {bd.get('border', 0)} |"
            )
        lines.append(
            f"\n**变化**：{result['delta_total']:+d}"
            f"（{result['delta_pct'] * 100:+.1f}%）"
        )

        return "\n".join(lines)
    except (DataAccessError, ValueError, TypeError) as e:
        return f"⚠️ 周期对比失败：{type(e).__name__}: {e}"
