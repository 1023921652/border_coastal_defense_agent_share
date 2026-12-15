"""方案生成服务核心（双路径路由，三入口共用）。

入口：
- 入口1（admin 按钮）：HTTP ``POST /api/v1/agent/coa-request`` → api 层
  create_task 调本模块
- 入口2（值班员对话）：主控 route_to_coa(targets) @tool → 同一核心
- 入口3（自动研判）：研判链逐目标威胁达「重要/严重」analyze_node
  fire-and-forget 调用（graph.py，suggestions/constraints 恒空 → 恒走算子）

**路径路由（用户裁定，service 单点）**：suggestions 与 constraints 全空
→ `_generate` 纯算子链（确定性原文六键，自动链天然走此路）；任一非空
→ `_generate_agent` 方案生成智能体（LLM 八段材料 → AgentPlanOutput 五键
同构结构化方案，融合值班员指令/约束）——**失败（构建/LLM/超时/校验拒）
WARN 回退 `_generate`**（作战语义：指挥端永远有方案）。

铁律：generate_and_dispatch **永不抛**——任何失败降级为 ⚠️ 文案返回
调用方，同时推送 coa_result error 帧（指挥端方案卡显示错误态）。

并发去重：in-flight 键=uuid 元组（生成中重复请求直返「生成中」文案，
防值班员连点触发双算子）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from app.agent.subagent.coa_agent.agent import ainvoke_plan_agent
from app.agent.subagent.coa_agent.exceptions import PlanAgentError
from app.agent.subagent.coa_agent.render import summarize_plan
from app.agent.tool._shared.operators import (
    af_assess_intent,
    af_assess_situation,
    af_evaluate_threat,
    af_plan_generation,
    build_target_schema,
)
from app.c2 import client as c2
from app.c2.client import aget_knowledge, aget_scenario
from app.situation.repository import (
    get_coa_record,
    get_latest_card,
    update_coa,
)
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)

_in_flight: set[tuple[str, ...]] = set()
_in_flight_lock = asyncio.Lock()

# 方案帧 headline 模板（uuid 串过长截断；接口文档 6.2 headline ≤60 字符）
_HEADLINE_MAX = 60


def _build_headline(targets: list[str], *, agent: bool = False) -> str:
    """headline=「{uuid 串}处置方案」模板（服务端定值，非 LLM 产物；
    智能体路径加「（智能体）」后缀供指挥端区分来源）。"""
    raw = f"{','.join(targets)}处置方案" + ("（智能体）" if agent else "")
    return raw[:_HEADLINE_MAX]


def _append_operator_sections(plan_text: str, suggestions: str, constraints: str) -> str:
    """planText 尾部追加「值班员处置指令/处置约束」段（纯文本拼接，非 LLM）。

    满足接口文档 6.2.4「约束段完整体现」——值班员输入原样呈现，不加工。
    两参数均空时 planText 原样返回。
    """
    sections: list[str] = [plan_text.rstrip()]
    if suggestions:
        sections.append(f"## 值班员处置指令\n{suggestions}")
    if constraints:
        sections.append(f"## 值班员处置约束\n{constraints}")
    return "\n\n".join(sections)


async def _publish(envelope: dict) -> bool:
    """coa_result 帧经 c2 客户端推送（零重试永不抛；成功 True/失败 False）。"""
    return await c2.push_coa_result(envelope)


async def generate_and_dispatch(
    targets: list[str], suggestions: str = "", constraints: str = ""
) -> str:
    """凭目标 uuid 列表生成处置方案：窗口重建 → 算子 → 回填 → 推 coa_result 帧。

    suggestions 为值班员人工处置指令、constraints 为人工处置约束（admin
    确认对话框 / 值班员口头指令），均可留空——以纯文本追加段并入 planText
    尾部（非 LLM）。永不抛；返回方案短摘要（成功）或 ⚠️ 文案（失败/生成中）。
    """
    key = tuple(targets)
    async with _in_flight_lock:
        if key in _in_flight:
            # 去重键只按目标集合：生成中不比较指令差异，防连点双算子
            return f"目标 {','.join(targets)} 的处置方案正在生成中，请稍候。"
        _in_flight.add(key)
    # trace 上下文在 task 运行期 set（阶段Ⅳ 方案生成链路锚点）：_generate 内
    # 的算子/c2 接口 span 自动挂本链路
    trace_id = trace_context.new_trace_id("coa")
    token = trace_context.set_trace(trace_id)
    t0 = time.monotonic()
    # 路径路由（用户裁定）：指令/约束全空 → 纯算子链；任一非空 → 智能体链
    # （失败内部回退算子）。自动链（graph）恒传空串 → 恒走算子。
    use_agent = bool(suggestions or constraints)
    try:
        result = await (
            _generate_agent(targets, suggestions, constraints)
            if use_agent
            else _generate(targets, suggestions, constraints)
        )
        ok = not result.startswith("⚠️")
        recorder.record_span(
            interface="coa_round", name="方案生成轮次",
            agent="plan_agent" if use_agent else "plan", stage_no=4,
            trace_id=trace_id, ok=ok,
            duration_ms=(time.monotonic() - t0) * 1000,
            input_summary=(
                f"targets={','.join(targets)}"
                + (f" 指令={suggestions[:60]}" if suggestions else "")
                + (f" 约束={constraints[:60]}" if constraints else "")
            ),
            output_summary=result[:200] if ok else None,
            error=None if ok else result,
            request={"targets": targets, "suggestions": suggestions,
                     "constraints": constraints},
        )
        return result
    finally:
        trace_context.reset_trace(token)
        async with _in_flight_lock:
            _in_flight.discard(key)


async def _generate(targets: list[str], suggestions: str, constraints: str) -> str:
    # monotonic 起点：单调时钟不受系统时钟跳变（activator._last_push_ts 同范式）
    t0 = time.monotonic()
    label = ",".join(targets)

    # 1. 关联态势卡（situationId 来源；无卡无法关联 → ⚠️ 不推送不瞎造）
    try:
        card = await get_latest_card()
    except Exception:  # noqa: BLE001 —— 核心永不抛
        logger.exception("[coa] 最新态势卡查询失败 targets=%s", label)
        card = None
    if card is None or not card.get("situationId"):
        msg = "当前无研判态势卡，无法关联处置方案"
        logger.warning("[coa] %s targets=%s", msg, label)
        return f"⚠️ {msg}"
    situation_id = str(card["situationId"])

    # 2. 窗口按 uuid 重建航迹（missing 目标跳过 WARN；全 missing ⚠️ 不瞎造）
    schemas = []
    missing: list[str] = []
    for uuid in targets:
        schema = await build_target_schema(uuid)
        if schema is None:
            missing.append(uuid)
        else:
            schemas.append(schema)
    if missing:
        logger.warning("[coa] 目标不在航迹窗口跳过 sid=%s missing=%s", situation_id, missing)
    if not schemas:
        msg = f"目标 {label} 均不在航迹窗口内，无法重建算子输入"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ {msg}"

    # 3. 算子链：scenario/knowledge 回环拉取（失败回退本地兜底）→ 回灌 → plan
    try:
        scenario = await aget_scenario()
        # 链式回灌：先跑态势算子拿逐目标意图/威胁，plan 消费同一份结论
        # （失败降级为不回灌——plan 内部自算，链路不断）
        intent_results = threat_results = None
        try:
            sit = await af_assess_situation(schemas, scenario)
            summaries = sit.get("targetSummaries") or []
            intent_results = {
                s["uuid"]: s["intent"] for s in summaries if s.get("uuid") and s.get("intent")
            }
            threat_results = {
                s["uuid"]: s["threat"] for s in summaries if s.get("uuid") and s.get("threat")
            }
        except Exception as e:  # noqa: BLE001 —— 回灌是增强不是前置条件
            logger.warning("[coa] 态势回灌降级（plan 内部自算）sid=%s: %r", situation_id, e)
        r = await af_plan_generation(
            schemas, scenario, await aget_knowledge(), intent_results, threat_results
        )
    except Exception as e:  # noqa: BLE001 —— 核心永不抛
        logger.warning(
            "[coa] 方案算子不可达 sid=%s elapsed=%.2fs: %r",
            situation_id, time.monotonic() - t0, e,
        )
        await _try_publish_error(situation_id, "处置方案生成失败（方案算子不可达），请稍后重试")
        return f"⚠️ 态势 {situation_id} 方案生成失败（方案算子不可达：{type(e).__name__}）"

    payload = {k: r.get(k) for k in ("summary", "targetPlans", "timeline", "resourceUsage", "planText")}
    if not payload.get("targetPlans"):
        msg = "方案算子未返回逐目标方案"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ 态势 {situation_id} {msg}"

    structured = {
        "summary": payload["summary"],
        "targetPlans": payload["targetPlans"],
        "timeline": payload["timeline"],
        "resourceUsage": payload["resourceUsage"],
        # ④ 值班员指令/约束非空时尾部追加纯文本段（6.2.4 约束段完整体现；
        # 智能体路径失败回退到此同样受益）
        "planText": _append_operator_sections(
            payload["planText"], suggestions, constraints
        ),
    }
    headline = _build_headline(targets)

    # 5. 回填 MySQL
    try:
        if not await update_coa(situation_id, structured):
            logger.warning("[coa] 方案回填未命中行 sid=%s（记录可能已被清理）", situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa] 方案回填失败 sid=%s（不影响下发）", situation_id, exc_info=True)

    # 6. 推送 coa_result 帧（算子六键原文；对话/自动入口也推，指挥端同步弹方案框）
    envelope = {
        "situationId": situation_id,
        "headline": headline,
        **structured,
        # source=generate：新生成帧 → 前端自动弹框
        "source": "generate",
    }
    if missing:
        logger.info(
            "[coa] 处置方案已生成下发 sid=%s targets=%d missing=%s elapsed=%.2fs",
            situation_id, len(schemas), missing, time.monotonic() - t0,
        )
    else:
        logger.info(
            "[coa] 处置方案已生成下发 sid=%s targets=%d elapsed=%.2fs",
            situation_id, len(schemas), time.monotonic() - t0,
        )
    if not await _publish(envelope):
        logger.warning(
            "[coa] 方案帧推送失败（方案已回填 MySQL）sid=%s elapsed=%.2fs",
            situation_id, time.monotonic() - t0,
        )
    return summarize_plan(structured)


# ============ 方案生成智能体路径（LLM，suggestions/constraints 任一非空）============


def _dump_json(obj) -> str:
    """材料 JSON 序列化（ensure_ascii 保中文可读；失败返占位防断链）。"""
    try:
        return json.dumps(obj, ensure_ascii=False)
    except Exception:  # noqa: BLE001 —— 材料 bug 不阻断回退链
        return "（数据序列化失败）"


def _intent_summary(intent: dict | None) -> str:
    """意图研判材料段（primary+置信+次优 betp 摘要——evidence 六证据体量大，
    对方案决策增量有限，摘要注入控 token；None=算子失败如实标注）。"""
    if not isinstance(intent, dict) or not intent:
        return "（研判不可得）"
    betp = intent.get("betp") if isinstance(intent.get("betp"), dict) else {}
    betp_part = f" 次优分布 {_dump_json(betp)}" if betp else ""
    amb = "（意图待定）" if intent.get("ambiguous") else ""
    return (
        f"{intent.get('primaryLabel') or '意图待定'}{amb}"
        f"（置信 {intent.get('confidence', 0):.2f}）{betp_part}"
    )


def _threat_summary(threat: dict | None) -> str:
    """威胁评估材料段（指数/等级/四因子/首要要地全量——方案分层依据）。"""
    if not isinstance(threat, dict) or not threat:
        return "（研判不可得）"
    criteria = threat.get("criteria") if isinstance(threat.get("criteria"), dict) else {}
    crit_part = f" 因子 {_dump_json(criteria)}" if criteria else ""
    asset_part = (
        f" 首要要地 {threat['primaryAsset']}"
        if threat.get("primaryAsset") else ""
    )
    return (
        f"指数 {threat.get('threatIndex', 0):.2f}（{threat.get('levelLabel') or '--'}）"
        f"{asset_part}{crit_part}"
    )


def _build_plan_material(
    schemas: list[dict],
    scenario: dict,
    knowledge: dict,
    intent_results: dict[str, dict | None],
    threat_results: dict[str, dict | None],
    suggestions: str,
    constraints: str,
) -> str:
    """智能体八段材料 md（知识图谱/想定/航迹/意图/威胁/指令/约束/目标）。

    航迹逐点平铺（t/经纬度/高度/速度——算子同源输入）；意图摘要、威胁
    全量（见 _intent_summary/_threat_summary 取舍注释）。
    """
    lines = [f"【防御知识图谱】\n{_dump_json(knowledge)}"]
    lines.append(f"【想定上下文】\n{_dump_json(scenario)}")
    track_lines = []
    for s in schemas:
        pts = [
            f"t={p.get('t')}s ({p.get('longitude')},{p.get('latitude')}) "
            f"alt {p.get('altitude')}m v {p.get('speed')}m/s"
            for p in (s.get("track") or [])
            if isinstance(p, dict)
        ]
        track_lines.append(
            f"- {s.get('uuid')}（{s.get('type')}/{s.get('iff')}）：\n  " + "\n  ".join(pts)
        )
    lines.append("【目标航迹】\n" + "\n".join(track_lines))
    intent_lines = [
        f"- {uid}：{_intent_summary(ir)}" for uid, ir in intent_results.items()
    ]
    lines.append("【意图研判结果】\n" + "\n".join(intent_lines))
    threat_lines = [
        f"- {uid}：{_threat_summary(tr)}" for uid, tr in threat_results.items()
    ]
    lines.append("【威胁评估结果】\n" + "\n".join(threat_lines))
    lines.append(f"【值班员处置指令】\n{suggestions or '（无）'}")
    lines.append(f"【处置约束】\n{constraints or '（无）'}")
    lines.append(f"【处置目标】\n{','.join(s.get('uuid', '?') for s in schemas)}")
    lines.append("请按输出契约生成处置方案 JSON。")
    return "\n\n".join(lines)


async def _generate_agent(
    targets: list[str], suggestions: str, constraints: str
) -> str:
    """方案生成智能体链（LLM）：材料 → 结构化方案 → 落库 → source=agent 帧。

    双层 monotonic 计时（LLM 段单独 + 全链），成功 INFO / 失败 WARN 终端
    打印（失败耗时是超时诊断关键）。任何失败 WARN 后**回退 `_generate`**
    """
    t0 = time.monotonic()
    label = ",".join(targets)

    async def _fallback(reason: str) -> str:
        logger.warning(
            "[coa-agent] %s，回退纯算子链 targets=%s total=%.2fs",
            reason, label, time.monotonic() - t0,
        )
        return await _generate(targets, suggestions, constraints)

    # 1. 关联态势卡（无卡回退算子链——由 _generate 统一返回 ⚠️ 语义）
    try:
        card = await get_latest_card()
    except Exception:  # noqa: BLE001
        logger.exception("[coa-agent] 最新态势卡查询失败 targets=%s", label)
        card = None
    if card is None or not card.get("situationId"):
        return await _fallback("无研判态势卡")
    situation_id = str(card["situationId"])

    # 2. 窗口按 uuid 重建航迹（全 missing 回退算子链走既有 error 帧语义）
    schemas: list[dict] = []
    missing: list[str] = []
    for uuid in targets:
        schema = await build_target_schema(uuid)
        if schema is None:
            missing.append(uuid)
        else:
            schemas.append(schema)
    if missing:
        logger.warning(
            "[coa-agent] 目标不在航迹窗口跳过 sid=%s missing=%s", situation_id, missing
        )
    if not schemas:
        return await _fallback("目标均不在航迹窗口")

    # 3. 想定/知识库 + 逐目标并行意图/威胁（refresh_maritime_assessment 同款
    #    gather 范式；单目标失败降级 None → 材料标注「研判不可得」不阻断）
    try:
        scenario = await aget_scenario()
        knowledge = await aget_knowledge()
    except Exception as e:  # noqa: BLE001
        return await _fallback(f"想定/知识库不可得: {type(e).__name__}")

    async def _intent_one(s: dict) -> dict | None:
        try:
            return await af_assess_intent(s, scenario)
        except Exception:  # noqa: BLE001 —— 单目标失败不阻断智能体
            logger.warning("[coa-agent] 意图算子失败 uuid=%s", s.get("uuid"))
            return None

    intent_list = await asyncio.gather(*[_intent_one(s) for s in schemas])
    # af_assess_intent 返回 {uuid, intent, featuresSummary} 整包——入口统一
    # 拆出 intent 子对象（IntentResult）：材料段与威胁回灌（算子契约
    # extra=forbid 拒整包外层键）同口径直用，防再漏拆
    intent_results = {
        s["uuid"]: (ir or {}).get("intent") for s, ir in zip(schemas, intent_list)
    }

    async def _threat_one(s: dict, ir: dict | None) -> dict | None:
        # ir 即 IntentResult 子对象（上方入口已拆整包）——graph 的
        # _fanout_threat 与 _generate 的回灌同口径
        try:
            return await af_evaluate_threat(s, scenario, intent_result=ir)
        except Exception:  # noqa: BLE001
            logger.warning("[coa-agent] 威胁算子失败 uuid=%s", s.get("uuid"))
            return None

    threat_list = await asyncio.gather(*[
        _threat_one(s, intent_results.get(s["uuid"])) for s in schemas
    ])
    threat_results = {s["uuid"]: tr for s, tr in zip(schemas, threat_list)}

    # 4. 八段材料 → LLM（LLM 段单独计时——耗时大头，超时诊断关键）
    material = _build_plan_material(
        schemas, scenario, knowledge,
        intent_results, threat_results, suggestions, constraints,
    )
    t_llm = time.monotonic()
    try:
        parsed = await ainvoke_plan_agent(material)
    except PlanAgentError as e:
        return await _fallback(
            f"智能体失败（llm={time.monotonic() - t_llm:.2f}s）: {e.detail or e}"
        )
    llm_elapsed = time.monotonic() - t_llm

    # 5. 落库（AgentPlanOutput 五键与算子六键同构，MySQL 回填同款后写赢）
    structured = parsed.model_dump()
    try:
        if not await update_coa(situation_id, structured):
            logger.warning("[coa-agent] 方案回填未命中行 sid=%s（记录可能已被清理）", situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa-agent] 方案回填失败 sid=%s（不影响下发）", situation_id, exc_info=True)

    # 6. 推送 coa_result 帧（source=agent → 前端弹框 + W5 并行推演标「智能体推演」）
    envelope = {
        "situationId": situation_id,
        "headline": _build_headline(targets, agent=True),
        **structured,
        "source": "agent",
    }
    if missing:
        logger.info(
            "[coa-agent] 生成成功 targets=%d missing=%s sid=%s llm=%.2fs total=%.2fs source=agent",
            len(schemas), missing, situation_id, llm_elapsed, time.monotonic() - t0,
        )
    else:
        logger.info(
            "[coa-agent] 生成成功 targets=%d sid=%s llm=%.2fs total=%.2fs source=agent",
            len(schemas), situation_id, llm_elapsed, time.monotonic() - t0,
        )
    if not await _publish(envelope):
        logger.warning(
            "[coa-agent] 方案帧推送失败（方案已回填 MySQL）sid=%s total=%.2fs",
            situation_id, time.monotonic() - t0,
        )
    return summarize_plan(structured)


async def _try_publish_error(situation_id: str, error: str) -> None:
    """error 帧尽力而为（推送故障不能掩盖业务失败文案）。"""
    if not await _publish({"situationId": situation_id, "error": error}):
        logger.warning("[coa] error 帧推送失败 sid=%s", situation_id)


async def refresh_override_and_publish(situation_id: str) -> bool:
    """指挥员修改后方案回写后刷新指挥端：取整行 → override 帧 → 推 coa_result。

    供 PUT /api/v1/agent/situation/{sid}/coa 端点调用（写库由调用方完成
    update_coa_override，本函数只负责帧组装与推送）。override 载荷与算子
    方案同构（六键），帧取 override 六键 + source="override"（前端不重弹）。
    返回推送是否成功（False 仅 WARN，调用方仍返回 200——写库已成功）。
    """
    record = await get_coa_record(situation_id)
    if record is None:
        logger.warning("[coa] refresh_override 未命中行 sid=%s", situation_id)
        return False
    override = record.get("coa_override_json") or {}
    envelope = {
        "situationId": situation_id,
        "headline": (override.get("planText") or "")[:_HEADLINE_MAX] or None,
        "summary": override.get("summary"),
        "targetPlans": override.get("targetPlans"),
        "timeline": override.get("timeline"),
        "resourceUsage": override.get("resourceUsage"),
        "planText": override.get("planText"),
        # source=override：PUT 回写后的刷新帧 → 前端不重弹（用户刚主动关框）
        "source": "override",
    }
    return await _publish(envelope)
