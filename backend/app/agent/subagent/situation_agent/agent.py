"""态势分析智能体（situation agent）——研判链 AI 文案层（原海防分析实例整体迁入）。

独立记忆：checkpointer=get_subagent_checkpointer("situation") + thread
"situation-auto"（无冒号铁律）——历轮研判矩阵与结论自累积，四段文案的
【轮间变化】【前兆预警】【预警抖动】三段对比取材自用。

consult 记忆注入（用户裁定）：每轮研判成功后把 (当轮材料 HumanMessage,
结论 AIMessage) 对注入海防咨询智能体记忆（maritime namespace +
maritime-auto thread，aupdate_state bridge 回写同范式）——消息格式与旧
分析实例直接写入的完全一致（[当轮研判 ts] 矩阵 + 结论 JSON），存量 Redis
记忆无缝衔接；降级轮不注入（防坏输出污染 consult 记忆）。

降级铁律：ainvoke_situation_agent 任何异常（构建/LLM/超时/校验失败）→
返回 None（不抛），调用方走模板降级，card 必推。tools=[] 确定性快路径；
只产 card 的**文案层**（headline 标题 + synthesis_text 综合分析），
score/level/position 等数据字段由算子确定性生成，prompt 铁律禁止编造。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from app.agent.checkpointer import get_subagent_checkpointer
from app.agent.llm import get_llm_no_thinking
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent._shared import (
    last_ai_text,
    model_node_name,
    prune_thread_memory,
    propagate_tenant_context_from_config,
)
from app.agent.subagent.situation_agent.prompts import SITUATION_AGENT_SYSTEM_PROMPT
from app.agent.subagent.situation_agent.schemas import AnalysisCardText
from app.core.config import settings
from app.core.time import now_bj_aware
from app.trace import recorder

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）
SITUATION_AGENT_THREAD_ID = "situation-auto"

# 矩阵摘要最多列出的目标数（防 N 大撑爆 prompt / 回写消息）
_MATRIX_MAX_LINES = 200

# 分级告警注入上限（synthesis.alerts；防 N 大撑爆 prompt 与记忆）
_ALERTS_MAX_LINES = 30

# synthesis 目标详情行上限（每行信息密度高，严于矩阵 200）
_TARGETS_MAX_LINES = 50

# 注入 consult 的墙钟上限（aupdate_state 常规毫秒级；防 Redis 抖动拖慢研判轮）
_CONSULT_WRITEBACK_TIMEOUT_SEC = 10.0

# 进程级单例 + 共享构建锁（照抄 rag_search/agent.py 双检范式）
_agent = None
_build_lock = asyncio.Lock()


async def get_situation_agent():
    """单例：pydantic 契约（schema 进 prompt + 输出校验），专供 analyze_node。
    构建失败 raise → ainvoke_situation_agent 捕获走模板降级。"""
    global _agent
    if _agent is not None:
        return _agent
    async with _build_lock:
        if _agent is not None:
            return _agent
        try:
            checkpointer = await get_subagent_checkpointer("situation")
            _agent = create_agent(
                model=get_llm_no_thinking(),
                tools=[],
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="situation_agent",
                system_prompt=SITUATION_AGENT_SYSTEM_PROMPT,
            )
            logger.info(
                "[situation-agent] situation_agent built (checkpointer=%s)",
                "enabled" if checkpointer is not None else "none",
            )
        except Exception:
            logger.exception("[situation-agent] 构建失败（本轮降级，下次重建）")
            raise
    return _agent


def reset_situation_agent() -> None:
    """测试用：重置单例。"""
    global _agent
    _agent = None


def _agent_config() -> dict:
    """后台 task 无 HTTP 入口，contextvar 为空——tenant 三元组显式进 config，
    由 propagate_tenant_context_from_config 重建。"""
    return {
        "configurable": {
            "thread_id": SITUATION_AGENT_THREAD_ID,
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 8,
    }


def _matrix_lines(matrix: dict) -> str:
    lines = []
    # sorted是从小到大排序
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threatIndex", 0.0))[:_MATRIX_MAX_LINES]:
        status = "" if m.get("status") == "ok" else "（研判降级）"
        amb = "（意图待定）" if m.get("ambiguous") else ""
        lines.append(
            f"- {tid}（{m.get('iff', 'unknown')}）{m.get('typeLabel')}："
            f"{m.get('intentLabel')}{amb}（置信 {float(m.get('confidence') or 0):.2f}）/ "
            f"威胁指数 {m.get('threatIndex', 0.0):.2f}（{m.get('threatLevelLabel')}）/ "
            f"@{m.get('zone')} {m.get('maneuver')} CPA {m.get('cpa', 0.0):.0f}m "
            f"TCPA {m.get('tcpa', 0.0):.0f}s{status}"
        )
    hidden = len(matrix) - min(len(matrix), _MATRIX_MAX_LINES)
    if hidden > 0:
        lines.append(f"（仅列前 {_MATRIX_MAX_LINES}，余 {hidden} 略）")
    return "\n".join(lines)


# ---- user 注入渠道（用户裁定：数据尽可能取自 synthesis，matrix 仅降级兜底） ----
#
# 渠道划分：synthesis.targetSummaries 覆盖到的目标（含逐目标算子失败后
# synthesis 内部重算的目标——graph assemble 传全量 schemas，operator 对缺
# 预计算者内部 evaluate_threat_core 重算）注入全量信息；matrix 中
# status!="ok" 的目标行尾标「（研判降级）」保留降级语义。synthesis 整体
# 降级（fallback_synthesis 无 targetSummaries）或防御性 uuid 缺失时，
# 未覆盖目标回落矩阵行兜底块（复用 _matrix_lines 行格式，行为与旧版一致）。


def _is_num(v) -> bool:
    """严格数值判定（bool 是 int 子类，显式排除——防 True 被当 1 格式化）。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _fmt(v, digits: int = 2) -> str:
    """数值防御格式化：非数/非有限值返 '--'（fallback/缺字段路径不炸）。"""
    if not _is_num(v) or not math.isfinite(v):
        return "--"
    return f"{v:.{digits}f}"


def _m_to_km(v) -> str:
    """米 → km 文本（1 位小数）；非数返 '--'（算子出口单位 m，注入侧换算）。"""
    if not _is_num(v) or not math.isfinite(v):
        return "--"
    return f"{v / 1000:.1f}km"


def _betp_second(betp: dict) -> str:
    """betp 次优意图段（键 值）——意图转变/前兆分析取材。

    键为算子意图枚举（英文短码），值 top1 已由 primaryLabel 中文表达，
    次优保留原键（不在 backend 建镜像中文映射，防两处漂移）；不足两项
    （空/单元素）返空串，调用方整段省略。"""
    if not isinstance(betp, dict):
        return ""
    items = [(k, v) for k, v in betp.items() if isinstance(k, str) and k and _is_num(v)]
    if len(items) < 2:
        return ""
    items.sort(key=lambda kv: kv[1], reverse=True)
    return f"次优 {items[1][0]} {_fmt(items[1][1])}"


def _synthesis_global_lines(synthesis: dict) -> list[str]:
    """synthesis 全局增量块行：要地威胁 / 处置优先级 / 分级告警。

    全部 get 带默认——fallback_synthesis 降级路径字段可缺失，块空整块
    省略；告警超 _ALERTS_MAX_LINES 截断标注（镜像 _MATRIX_MAX_LINES 范式）。"""
    lines: list[str] = []
    assets = synthesis.get("assetThreats")
    if isinstance(assets, dict) and assets:
        parts = [
            f"{k} {_fmt(v)}"
            for k, v in assets.items()
            if isinstance(k, str) and k and _is_num(v)
        ]
        if parts:
            lines.append("要地威胁：" + "、".join(parts))
    order = synthesis.get("priorityOrder")
    if isinstance(order, list) and order:
        tids = [t for t in order if isinstance(t, str) and t]
        if tids:
            lines.append("处置优先级：" + " > ".join(tids))
    alerts = synthesis.get("alerts")
    if isinstance(alerts, list):
        shown = [a for a in alerts if isinstance(a, str) and a]
        if shown:
            lines.append(f"分级告警（{len(shown)} 条）：")
            lines.extend(f"- {a}" for a in shown[:_ALERTS_MAX_LINES])
            hidden = len(shown) - _ALERTS_MAX_LINES
            if hidden > 0:
                lines.append(f"（仅列前 {_ALERTS_MAX_LINES}，余 {hidden} 略）")
    return lines


def _target_detail_line(tid: str, s: dict, degraded: bool) -> str:
    """单目标 synthesis 全量行：意图 / 威胁 / 运动三段。

    意图（置信+次优+待定标注）/ 威胁（指数+等级+首要要地+criteria 四因子）/
    运动（航向/高度/速度/位置/@区/机动/沿基线平行/CPA/TCPA/距要地与接近态/
    距基线/方位）——全部 get+数值防御，range/cpa/borderDistMean m→km 换算；
    degraded=True 行尾标「（研判降级）」（数值为 synthesis 内部重算口径）。"""
    intent = s.get("intent") if isinstance(s.get("intent"), dict) else {}
    threat = s.get("threat") if isinstance(s.get("threat"), dict) else {}
    feat = s.get("featuresSummary") if isinstance(s.get("featuresSummary"), dict) else {}
    pa = feat.get("primaryAsset") if isinstance(feat.get("primaryAsset"), dict) else {}

    # 意图段
    amb = "（意图待定）" if intent.get("ambiguous") else ""
    second = _betp_second(intent.get("betp"))
    second_part = f" {second}" if second else ""
    intent_part = (
        f"意图 {intent.get('primaryLabel') or '意图待定'}{amb}"
        f"（置信 {_fmt(intent.get('confidence'))}{second_part}）"
    )

    # 威胁段
    asset_part = (
        f" 首要要地 {threat['primaryAsset']}"
        if isinstance(threat.get("primaryAsset"), str) and threat["primaryAsset"]
        else ""
    )
    factors = threat.get("criteria") if isinstance(threat.get("criteria"), dict) else {}
    factor_txt = "·".join(
        f"{k}{_fmt(v)}"
        for k, v in factors.items()
        if isinstance(k, str) and k and _is_num(v)
    )
    factor_part = f" 因子 {factor_txt}" if factor_txt else ""
    threat_part = (
        f"威胁 {_fmt(threat.get('threatIndex'))}（{threat.get('levelLabel') or '--'}）"
        f"{asset_part}{factor_part}"
    )

    # 运动段（segs 空格拼接 + 后置距离关系段）
    segs: list[str] = []
    if _is_num(feat.get("headingDeg")):
        segs.append(f"航向{feat['headingDeg']:.0f}°")
    if _is_num(feat.get("altitude")):
        segs.append(f"高度{feat['altitude']:.0f}m")
    if _is_num(feat.get("speed")):
        segs.append(f"速度{feat['speed']:.1f}m/s")
    pos = feat.get("position")
    if (
        isinstance(pos, list)
        and len(pos) == 2
        and all(_is_num(x) for x in pos)
    ):
        segs.append(f"位置{pos[0]:.3f},{pos[1]:.3f}")
    if isinstance(feat.get("zone"), str) and feat["zone"]:
        segs.append(f"@{feat['zone']}")
    if isinstance(feat.get("maneuverLabel"), str) and feat["maneuverLabel"]:
        segs.append(feat["maneuverLabel"])
    if feat.get("borderParallel"):
        segs.append("沿基线平行")
    if isinstance(feat.get("bearingFromCenter"), str) and feat["bearingFromCenter"]:
        segs.append(f"方位 {feat['bearingFromCenter']}")

    tail = ""
    if _is_num(pa.get("cpa")):
        tail += f" CPA {_m_to_km(pa['cpa'])}"
    if _is_num(pa.get("tcpa_s")):
        tail += f" TCPA {pa['tcpa_s']:.0f}s"
    if isinstance(pa.get("name"), str) and pa["name"]:
        closing = " 接近中" if pa.get("closing") else ""
        tail += f" 距要地「{pa['name']}」{_m_to_km(pa.get('range'))}{closing}"
    if _is_num(feat.get("borderDistMean")):
        tail += f" 距基线 {_m_to_km(feat['borderDistMean'])}"

    move_part = f" / 运动 {' '.join(segs)}{tail}" if segs or tail else ""
    degraded_part = "（研判降级）" if degraded else ""
    return (
        f"- {tid}（{s.get('iff') or 'unknown'}）{s.get('typeLabel') or '--'}："
        f"{intent_part} / {threat_part}{move_part}{degraded_part}"
    )


def _synthesis_target_lines(
    matrix: dict, synthesis: dict
) -> tuple[list[str], set[str]]:
    """synthesis 逐目标详情行（块头 + 行列表；threatIndex 降序，上限截断标注）。

    返回 (行列表, 已覆盖 uuid 集)。降级标注查 matrix[tid].status（matrix 无
    该 uuid 视为非降级——覆盖集来自 synthesis，不在其中者走兜底块）。"""
    summaries = synthesis.get("targetSummaries")
    if not isinstance(summaries, list):
        return [], set()
    items = [s for s in summaries if isinstance(s, dict) and s.get("uuid")]
    if not items:
        return [], set()

    def _idx(s: dict) -> float:
        v = s.get("threat") if isinstance(s.get("threat"), dict) else {}
        return v.get("threatIndex") if _is_num(v.get("threatIndex")) else 0.0

    items.sort(key=_idx, reverse=True)
    covered = {str(s["uuid"]) for s in items}

    lines = [f"目标研判详情（{len(items)} 目标）："]
    for s in items[:_TARGETS_MAX_LINES]:
        tid = str(s["uuid"])
        m = matrix.get(tid)
        lines.append(_target_detail_line(tid, s, degraded=bool(m) and m.get("status") != "ok"))
    hidden = len(items) - min(len(items), _TARGETS_MAX_LINES)
    if hidden > 0:
        lines.append(f"（仅列前 {_TARGETS_MAX_LINES}，余 {hidden} 略）")
    return lines, covered


def _uncovered_matrix_lines(matrix: dict, covered: set[str]) -> str:
    """synthesis 未覆盖目标的矩阵行兜底块（块头 + 行，空覆盖返空串省略）。

    synthesis 整体降级（fallback_synthesis 无 targetSummaries）时 covered
    为空 = 全量矩阵兜底（与旧版行为一致）；正常轮 synthesis 全覆盖时
    返空串——矩阵块只承载「研判降级的目标」（用户裁定渠道划分）。"""
    rest = {tid: m for tid, m in matrix.items() if tid not in covered}
    if not rest:
        return ""
    return (
        f"目标研判矩阵（降级兜底 {len(rest)} 目标）：\n{_matrix_lines(rest)}"
    )


def _build_analysis_md(parsed: dict, matrix: dict, synthesis: dict) -> str:
    """由结构化字段 + 矩阵代码拼装 markdown（不让 LLM 输出双格式，拼装面小）。
    标题即 AI headline（与卡片一致）；降级路径 _fallback_analysis_md 用模板标题，
    两路径结构对齐，回写主控记忆格式统一。"""
    lines = [
        f"**{parsed.get('headline', '')}**",
        "",
        parsed.get("synthesis_text", ""),
        "",
        f"全局威胁等级「{synthesis.get('globalLevelLabel', '低')}」，"
        f"处置顺序：" + " > ".join(synthesis.get("priorityOrder") or []),
        "",
        "目标研判矩阵：",
    ]
    lines.extend(_matrix_lines(matrix).splitlines())
    return "\n".join(lines)


def _parse_card_text(text: str) -> AnalysisCardText | None:
    """LLM 文本 → AnalysisCardText（pydantic 校验）；失败返 None（模板降级）。
    防御：剥 markdown 围栏 → json.loads → 正则回退提取首个 {...} →
    model_validate（空 headline 等违反 schema 一律拒绝）。"""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    obj = None
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        m2 = re.search(r"\{.*\}", s, re.DOTALL)
        if m2:
            try:
                obj = json.loads(m2.group(0))
            except json.JSONDecodeError:
                obj = None
    if not isinstance(obj, dict):
        return None
    try:
        return AnalysisCardText.model_validate(obj)
    except ValidationError:
        return None


async def _writeback_to_consult(user_text: str, ai_text: str) -> None:
    """研判结论注入海防咨询智能体记忆（用户裁定，bridge 回写主控同范式）。

    消息对 (当轮材料 Human, LLM 原始结论 AI) 经 consult 实例 aupdate_state
    写入 maritime-auto thread——写入格式与旧分析实例直接 ainvoke 留下的完全
    一致，存量记忆无缝衔接；消息无 tool_calls → 路由 END 干净态。注入后
    滑窗裁剪 maritime-auto。consult 引用走函数内延迟 import 断耦合
    （maritime.agent 顶层不得回指本包，防 graph→本包→maritime.agent→
    tool.maritime→assembly 链上成环）。任何失败仅 WARN——研判已成功、
    card 已推，注入只是 consult 记忆增强，绝不反向阻塞研判返回。
    """
    try:
        # 延迟 import：MARITIME_AGENT_THREAD_ID 单一真相源在 consult 包
        from app.agent.subagent.maritime.agent import (
            MARITIME_AGENT_THREAD_ID,
            get_maritime_consult_agent,
        )

        consult = await get_maritime_consult_agent()
        config = {
            "configurable": {
                "thread_id": MARITIME_AGENT_THREAD_ID,
                "tenant_id": settings.tracks_system_tenant_id,
                "user_id": settings.tracks_system_user_id,
                "scopes": [],
            },
            "recursion_limit": 8,
        }
        await asyncio.wait_for(
            consult.aupdate_state(
                config,
                {"messages": [
                    HumanMessage(content=user_text),
                    AIMessage(content=ai_text),
                ]},
                as_node=model_node_name(consult),
            ),
            timeout=_CONSULT_WRITEBACK_TIMEOUT_SEC,
        )
        await prune_thread_memory(consult, MARITIME_AGENT_THREAD_ID)
        logger.info("[situation-agent] 研判结论已注入 consult 记忆（%s）",
                    MARITIME_AGENT_THREAD_ID)
    except Exception:  # noqa: BLE001 —— 注入是记忆增强，失败绝不阻断研判
        logger.warning("[situation-agent] 注入 consult 记忆失败（研判不受影响）",
                       exc_info=True)


_SUPERVISOR_WRITEBACK_TIMEOUT_SEC = 10.0

# 成功轮收尾（双回写 + 记忆滑窗）后台任务集（防 GC；照 graph.py
# _AUTO_COA_TASKS 范式）——defer_epilogue=True 时移出研判关键路径
_EPILOGUE_TASKS: set[asyncio.Task] = set()


def _on_epilogue_done(task: asyncio.Task) -> None:
    _EPILOGUE_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-agent] 研判收尾后台任务异常", exc_info=task.exception())


async def _epilogue(agent, user: str, raw_ai_text: str, analysis_md: str) -> None:
    """成功轮收尾三步：consult 回写 → supervisor 回写 → 自身记忆滑窗。

    三步串行墙钟上界 10+10s + 裁剪——直连链路 defer_epilogue=True 后台执行
    不阻塞下一轮；各步内部已带超时与 WARN-only 语义，此处整体兜底再吞一层。
    """
    try:
        await _writeback_to_consult(user, raw_ai_text)
        await _writeback_to_supervisor(user, analysis_md)
        await prune_thread_memory(agent, SITUATION_AGENT_THREAD_ID)
    except Exception:  # noqa: BLE001 —— 旁路增强失败绝不影响研判轮
        logger.warning("[situation-agent] 研判收尾（回写/滑窗）失败", exc_info=True)


async def _writeback_to_supervisor(user_text: str, ai_text: str) -> None:
    """研判结论注入主控值班员对话（supervisor-consult thread，镜像 consult 版）。

    主控双 thread 分离（用户裁定）后，值班员对话（supervisor-consult）不再与
    调度变体（supervisor-timer）共用 checkpoint——研判结论经本函数以问答对
    显式回写进 supervisor-consult，值班员提问「刚才研判结论」可直接引用。
    AI 内容传 analysis_md（四段 markdown，非 LLM 原始裸 JSON）：值班员对话
    可直接引用形态，且防历史里裸 JSON 先例诱导主控模仿输出 JSON。
    问答对带 PREF_EXCLUDE_FLAG 标记（additional_kwargs，随 checkpoint 序列化
    往返保留）——偏好总结中间件据此排除：系统回写不是值班员对话，计入会把
    画像学成研判智能体行为特征（曾出事故）。
    用主 graph 本尊（get_main_agent，lifespan 装配后注入）而非借用调度变体
    实例：aupdate_state 的 checkpoint channel 结构按写入 graph 记录，两 graph
    中间件面不同，用本尊消除异构隐性耦合。滑窗与值班员对话共享
    tracks_supervisor_memory_max_messages（研判注入每轮 2 条 + 对话轮同窗
    按完整轮裁剪）。任何失败仅 WARN——旁路增强，绝不反向阻塞研判返回。
    """
    try:
        # 延迟 import：主控常量/单例 getter 在 app.agent.main（其顶层依赖
        # 面大，函数内 import 与 consult 版同款断耦合）
        from app.agent.main import SUPERVISOR_CONSULT_THREAD_ID, get_main_agent
        from app.agent.middleware.preference_summarization import PREF_EXCLUDE_FLAG

        main = get_main_agent()
        if main is None:  # 主控未装配（lifespan 降级）——跳过不抛
            logger.info("[situation-agent] 主控实例未装配，跳过 supervisor 回写")
            return
        config = {
            "configurable": {
                "thread_id": SUPERVISOR_CONSULT_THREAD_ID,
                # 后台 task 无租户上下文铁律：显式带系统租户三元组
                "tenant_id": settings.tracks_system_tenant_id,
                "user_id": settings.tracks_system_user_id,
                "scopes": [],
            },
            "recursion_limit": 8,
        }
        await asyncio.wait_for(
            main.aupdate_state(
                config,
                {"messages": [
                    HumanMessage(content=user_text,
                                 additional_kwargs={PREF_EXCLUDE_FLAG: True}),
                    AIMessage(content=ai_text,
                              additional_kwargs={PREF_EXCLUDE_FLAG: True}),
                ]},
                as_node=model_node_name(main),
            ),
            timeout=_SUPERVISOR_WRITEBACK_TIMEOUT_SEC,
        )
        await prune_thread_memory(
            main, SUPERVISOR_CONSULT_THREAD_ID,
            limit=settings.tracks_supervisor_memory_max_messages,
        )
        logger.info("[situation-agent] 研判结论已注入 supervisor 会话（%s）",
                    SUPERVISOR_CONSULT_THREAD_ID)
    except Exception:  # noqa: BLE001 —— 旁路增强：失败仅 WARN，绝不影响研判主链路
        logger.warning("[situation-agent] 注入 supervisor 会话失败（研判不受影响）",
                       exc_info=True)


async def _ainvoke_situation_agent_impl(
    matrix: dict,
    synthesis: dict,
    *,
    defer_epilogue: bool = False,
    epilogue: bool = True,
) -> dict | None:
    """当轮分析：矩阵 + 综合算子结果 → {headline, synthesis_text, analysis_md}。

    智能体只产 headline 标题与四段结构 AI 研判文案（全局威胁等级由态势综合
    算子 globalThreatLevel 确定性承载）。【轮间变化】【前兆预警】【预警抖动】
    三段由智能体凭自身 checkpoint 对话记忆（situation-auto thread 历史消息
    中的历轮矩阵与研判结论）与当轮态势对比产出；记忆中无历史（首轮/Redis
    故障无 checkpointer）时按 prompt 铁律只输出【全局态势】段，自然降级。
    成功轮额外把 (user 原文, LLM 原始输出) 对注入 consult 记忆（见
    _writeback_to_consult）+ supervisor-consult 会话（见
    _writeback_to_supervisor，值班员对话直接引用历轮研判结论）。
    收尾三步（双回写 + 记忆滑窗）：默认串行 await（graph 旧路径不回归）；
    defer_epilogue=True（直连链路）改 create_task(_epilogue) 后台执行，
    移出研判关键路径（任务集 _EPILOGUE_TASKS 防 GC）。
    epilogue=False（route_to_situation_agent 工具版）：工具结果已在
    supervisor-consult 会话中，跳过整段收尾避免同会话重复注入。
    任何异常（构建/LLM/超时/结构化失败）→ None
    （不抛），调用方 headline 走模板降级、aiAssess 置 None，card 必推。
    """
    ts = now_bj_aware().strftime("%H:%M:%S")
    # user 材料渠道（用户裁定）：全局块 + synthesis 目标详情（全量信息）+
    # matrix 兜底块（仅 synthesis 未覆盖的目标——整体降级/防御性 uuid 缺失）。
    # parts 拼接、空块自然省略；span user_prompt 与 consult 注入零改动受益。
    parts = [
        f"[当轮研判 {ts}]",
        (
            f"态势算子：全局威胁等级「{synthesis.get('globalLevelLabel', '低')}」，"
            f"{synthesis.get('mainAttackText', '')}"
        ),
    ]
    parts.extend(_synthesis_global_lines(synthesis))
    detail_lines, covered = _synthesis_target_lines(matrix, synthesis)
    parts.extend(detail_lines)
    uncovered = _uncovered_matrix_lines(matrix, covered)
    if uncovered:
        parts.append(uncovered)
    parts.append("请结合历史推送态势输出本轮标题与四段结构分析 JSON。")
    user = "\n".join(p for p in parts if p)
    t0 = time.perf_counter()

    def _record(
        ok: bool,
        response: dict | None = None,
        error: str | None = None,
        ai_text: str | None = None,
    ) -> None:
        """L1 树「Ⅲ 态势分析智能体」节点 span（name 与 STAGE_LABELS 阶段名
        对齐；record 永不抛，与本函数「任何异常返 None」降级铁律正交）。

        对话面 flat：SystemMessage=系统提示 / HumanMessage=当轮材料注入 /
        AIMessage=LLM 原始输出（解析失败也如实记录——回复存在只是没过校验）；
        无工具链路故无 ToolMessage 键。"""
        recorder.record_span(
            interface="situation_agent", name="态势分析智能体", agent="research",
            stage_no=3, ok=ok,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=f"矩阵 {len(matrix)} 目标",
            output_summary=response.get("headline") if response else None,
            flat={
                "SystemMessage": SITUATION_AGENT_SYSTEM_PROMPT,
                "HumanMessage": user,
                "AIMessage": ai_text,
                "trigger": "timer",
                "thread_id": SITUATION_AGENT_THREAD_ID,
            },
            error=error,
        )

    try:
        agent = await get_situation_agent()
        config = _agent_config()
        async with propagate_tenant_context_from_config(config):
            t10 = time.perf_counter()
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user)]}, config=config
                ),
                timeout=settings.maritime_agent_timeout_sec,
            )
            logger.info(f"态势智能体响应耗时{time.perf_counter() - t10}")
    except Exception as e:  # noqa: BLE001 —— 降级铁律：任何异常返 None 不抛
        logger.warning("[situation-agent] 分析降级（无 AI 文案，模板兜底）", exc_info=True)
        _record(False, error=f"invoke failed: {type(e).__name__}: {e}")
        return None

    raw_ai_text = last_ai_text(final)
    sr = _parse_card_text(raw_ai_text)
    if sr is None:
        logger.warning("[situation-agent] 输出未过 AnalysisCardText 校验，降级（无 AI 文案，模板兜底）")
        _record(False, error="输出未过 AnalysisCardText 校验（模板降级）",
                ai_text=raw_ai_text)
        return None
    parsed = {
        "headline": sr.headline.strip()[:60],
        # 四段预算 200 字 + 4 个段标签与换行余量（防极端长文拖慢推送链）
        "synthesis_text": sr.synthesis_text.strip()[:240],
    }
    parsed["analysis_md"] = _build_analysis_md(parsed, matrix, synthesis)
    _record(True, response={"headline": parsed["headline"],
                            "synthesis_text": parsed["synthesis_text"]},
            ai_text=raw_ai_text)
    # consult 记忆增强（raw JSON——situation 自身四段取材靠 JSON 对比）+
    # supervisor-consult 会话注入（analysis_md——值班员可直接引用形态，防
    # 裸 JSON 模仿污染）；旁路失败均仅 WARN + 自身记忆滑窗。
    # 默认串行（双回写超时上界 10+10s < analyze_node 45s 预算）；
    # defer_epilogue=True 后台化（直连链路关键路径压低）
    if not epilogue:  # 工具版：结果已在 supervisor-consult 会话，跳过收尾避免重复注入
        return parsed
    if defer_epilogue:
        task = asyncio.create_task(
            _epilogue(agent, user, raw_ai_text, parsed["analysis_md"])
        )
        _EPILOGUE_TASKS.add(task)
        task.add_done_callback(_on_epilogue_done)
    else:
        await _writeback_to_consult(user, raw_ai_text)
        await _writeback_to_supervisor(user, parsed["analysis_md"])
        await prune_thread_memory(agent, SITUATION_AGENT_THREAD_ID)
    return parsed


# situation-auto thread 单写者锁：工具触发（route_to_situation_agent）与后台
# 研判轮并发 ainvoke 会交织 checkpoint 读写（fork 对话历史）——统一串行化
# 消除；锁内含 LLM wait_for，后台轮阻塞上界 = maritime_agent_timeout_sec。
_AGENT_INVOKE_LOCK = asyncio.Lock()


async def ainvoke_situation_agent(
    matrix: dict,
    synthesis: dict,
    *,
    defer_epilogue: bool = False,
    epilogue: bool = True,
) -> dict | None:
    """单写者锁包装（见 _AGENT_INVOKE_LOCK 注释）；参数与降级语义见
    _ainvoke_situation_agent_impl docstring。"""
    async with _AGENT_INVOKE_LOCK:
        return await _ainvoke_situation_agent_impl(
            matrix, synthesis, defer_epilogue=defer_epilogue, epilogue=epilogue
        )
