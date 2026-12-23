"""方案生成服务核心（双路径路由，三入口共用）。

入口：
- 入口1（admin 按钮）：HTTP ``POST /api/v1/agent/coa-request`` → api 层
  create_task 调本模块
- 入口2（值班员对话）：主控 route_to_coa(targets) @tool → 同一核心
- 入口3（自动研判）：研判链逐目标威胁达「重要/严重」analyze_node
  fire-and-forget 调用（graph.py，suggestions 恒空 → 恒走算子）

targets 为目标/目标组异构列表（接口 6.2）：元素 str=单目标、list=目标组
（组内单次算子调用共享弹药额度）；逐组调算子拼接 tasks。

**路径路由（用户裁定，service 单点）**：suggestions 空 → `_generate`
快速路径（算子产严格四字段 tasks（无 planText）→ coa_agent LLM 单次
总结逐任务 planText，失败/缺项回退模板渲染保底；自动链天然走此路）；
非空 → `_generate_agent` 方案生成智能体（LLM 八段材料 → AgentPlanOutput
tasks 同构契约，融合值班员指令与算子预案参考）——**失败（构建/LLM/
超时/校验拒）WARN 回退 `_generate`**（作战语义：指挥端永远有方案）。

输出四处同构（算子输出 / coa-result 帧 / coa-post body / override
落库）：``{situationId, headline, targetPlans[]}``，任务项
targetUuids/taskType/taskTypeLabel/planText/equipments。

铁律：generate_and_dispatch **永不抛**——任何失败降级为 ⚠️ 文案返回
调用方，同时推送 coa_result error 帧（指挥端方案卡显示错误态）。

并发去重：in-flight 键=分组展平元组（生成中重复请求直返「生成中」
文案，防值班员连点触发双算子）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Iterable

from app.agent.subagent.coa_agent.agent import ainvoke_plan_agent, ainvoke_plan_texts
from app.agent.subagent.coa_agent.exceptions import PlanAgentError
from app.agent.subagent.coa_agent.render import (
    fallback_task_plan_text,
    plan_brief,
    summarize_plan,
)
from app.agent.tool._shared.operators import (
    af_assess_situation,
    af_plan_generation,
    build_target_schema,
)
from app.c2 import client as c2
from app.c2.client import aget_knowledge, aget_scenario
from app.situation.repository import get_latest_card, update_coa
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)

_in_flight: set[tuple[tuple[str, ...], ...]] = set()
_in_flight_lock = asyncio.Lock()

# 方案帧 headline 模板（uuid 串过长截断；接口文档 headline ≤60 字符）
_HEADLINE_MAX = 60

# taskTypeLabel 确定性映射（LLM 路径输出纠偏——标签不允许模型自由发挥）
TASK_TYPE_LABELS = {"monitor": "监视", "soft kill": "软杀伤",
                    "intercept": "拦截", "none": "无"}


def _flatten(targets: Iterable[str | list[str]]) -> list[str]:
    """异构分组展平（保序；不做去重——入参已由端点/工具层校验）。"""
    out: list[str] = []
    for g in targets:
        if isinstance(g, list):
            out.extend(g)
        else:
            out.append(g)
    return out


def _as_groups(targets: Iterable[str | list[str]]) -> list[list[str]]:
    """异构列表 → 组列表（str 包成单元素组）。"""
    return [list(g) if isinstance(g, list) else [g] for g in targets]


def _build_headline(targets: Iterable[str | list[str]], *, agent: bool = False) -> str:
    """headline=「{uuid 串}的处置方案」模板（服务端定值，非 LLM 产物；
    智能体路径加「（智能体）」后缀供指挥端区分来源）。"""
    raw = f"{','.join(_flatten(targets))}的处置方案" + ("（智能体）" if agent else "")
    return raw[:_HEADLINE_MAX]


def _append_operator_section(tasks: list[dict], suggestions: str) -> None:
    """逐任务 planText 尾部追加「值班员处置指令」段（纯文本拼接，非 LLM；
    原地修改）。

    满足接口文档 6.2「指令完整体现」——值班员输入原样呈现，不加工。
    suggestions 为空时不动。
    """
    if not suggestions:
        return
    for t in tasks:
        pt = t.get("planText")
        if pt:
            t["planText"] = f"{str(pt).rstrip()}\n\n## 值班员处置指令\n{suggestions}"


async def _publish(envelope: dict) -> bool:
    """coa_result 帧经 c2 客户端推送（零重试永不抛；成功 True/失败 False）。"""
    return await c2.push_coa_result(envelope)


async def generate_and_dispatch(
    targets: list[str | list[str]], suggestions: str = ""
) -> str:
    """凭目标/目标组列表生成处置方案：窗口重建 → 逐组算子 → 回填 → 推帧。

    suggestions 为值班员人工处置指令（admin 确认对话框 / 值班员口头
    指令），可留空。永不抛；返回方案短摘要（成功）或 ⚠️ 文案（失败/
    生成中）。
    """
    key = tuple(tuple(g) if isinstance(g, list) else (g,) for g in targets)
    flat = _flatten(targets)
    async with _in_flight_lock:
        if key in _in_flight:
            # 去重键只按分组集合：生成中不比较指令差异，防连点双算子
            return f"目标 {','.join(flat)} 的处置方案正在生成中，请稍候。"
        _in_flight.add(key)
    # trace 上下文在 task 运行期 set（阶段Ⅳ 方案生成链路锚点）：_generate 内
    # 的算子/c2 接口 span 自动挂本链路
    trace_id = trace_context.new_trace_id("coa")
    token = trace_context.set_trace(trace_id)
    t0 = time.monotonic()
    # 路径路由（用户裁定）：指令空 → 纯算子链；非空 → 智能体链（失败内部
    # 回退算子）。自动链（graph）恒传空串 → 恒走算子。
    use_agent = bool(suggestions)
    try:
        result = await (
            _generate_agent(targets, suggestions)
            if use_agent
            else _generate(targets, suggestions)
        )
        ok = not result.startswith("⚠️")
        recorder.record_span(
            interface="coa_round", name="方案生成轮次",
            agent="plan_agent" if use_agent else "plan", stage_no=4,
            trace_id=trace_id, ok=ok,
            duration_ms=(time.monotonic() - t0) * 1000,
            input_summary=(
                f"targets={','.join(flat)}"
                + (f" 指令={suggestions[:60]}" if suggestions else "")
            ),
            output_summary=result[:200] if ok else None,
            error=None if ok else result,
            request={"targets": targets, "suggestions": suggestions},
        )
        return result
    finally:
        trace_context.reset_trace(token)
        async with _in_flight_lock:
            _in_flight.discard(key)


async def _load_card_and_schemas(
    targets: list[str | list[str]], tag: str
) -> tuple[str | None, dict[str, dict], list[str]]:
    """公共前置：取关联态势卡 + 窗口重建航迹。

    返回 (situation_id, schema_by_uuid, missing)；无卡 situation_id=None
    （调用方各自走 ⚠️/回退语义）。"""
    flat = _flatten(targets)
    label = ",".join(flat)
    try:
        card = await get_latest_card()
    except Exception:  # noqa: BLE001 —— 核心永不抛
        logger.exception("[%s] 最新态势卡查询失败 targets=%s", tag, label)
        card = None
    if card is None or not card.get("situationId"):
        return None, {}, []
    situation_id = str(card["situationId"])

    schema_by_uuid: dict[str, dict] = {}
    missing: list[str] = []
    for uuid in flat:
        schema = await build_target_schema(uuid)
        if schema is None:
            missing.append(uuid)
        else:
            schema_by_uuid[uuid] = schema
    return situation_id, schema_by_uuid, missing


async def _generate(targets: list[str | list[str]], suggestions: str) -> str:
    # monotonic 起点：单调时钟不受系统时钟跳变（activator._last_push_ts 同范式）
    t0 = time.monotonic()
    flat = _flatten(targets)
    label = ",".join(flat)

    # 1~2. 关联态势卡 + 窗口重建（无卡 ⚠️ 不推送不瞎造；missing 组内剔除、
    #     组剔空整组消失；全 missing ⚠️ + error 帧）
    situation_id, schema_by_uuid, missing = await _load_card_and_schemas(targets, "coa")
    if situation_id is None:
        msg = "当前无研判态势卡，无法关联处置方案"
        logger.warning("[coa] %s targets=%s", msg, label)
        return f"⚠️ {msg}"
    if missing:
        logger.warning("[coa] 目标不在航迹窗口跳过 sid=%s missing=%s",
                       situation_id, missing)
    groups = [
        g for g in ([u for u in grp if u in schema_by_uuid]
                    for grp in _as_groups(targets)) if g
    ]
    if not groups:
        msg = f"目标 {label} 均不在航迹窗口内，无法重建算子输入"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ {msg}"

    # 3. 算子链：scenario/knowledge 回环拉取（失败回退本地兜底）→ 回灌 →
    #    逐组调算子拼接 tasks（单组失败 WARN 跳过，全组失败 error 帧）
    try:
        scenario = await aget_scenario()
        # 链式回灌：先跑态势算子拿逐目标意图/威胁，plan 消费同一份结论
        # （失败降级为不回灌——plan 内部自算，链路不断）
        intent_results = threat_results = None
        all_schemas = [schema_by_uuid[u] for g in groups for u in g]
        try:
            sit = await af_assess_situation(all_schemas, scenario)
            summaries = sit.get("targetSummaries") or []
            intent_results = {
                s["uuid"]: s["intent"] for s in summaries if s.get("uuid") and s.get("intent")
            }
            threat_results = {
                s["uuid"]: s["threat"] for s in summaries if s.get("uuid") and s.get("threat")
            }
        except Exception as e:  # noqa: BLE001 —— 回灌是增强不是前置条件
            logger.warning("[coa] 态势回灌降级（plan 内部自算）sid=%s: %r",
                           situation_id, e)
        knowledge = await aget_knowledge()
        tasks: list[dict] = []
        group_failures: list[str] = []   # 单组失败首因（诊断透出进 error 帧）
        contract_stale = False           # 算子返回旧契约（版本陈旧识别）
        for g in groups:
            g_schemas = [schema_by_uuid[u] for u in g]
            try:
                r = await af_plan_generation(
                    g_schemas, scenario, knowledge, intent_results, threat_results
                )
            except Exception as e:  # noqa: BLE001 —— 单组失败跳过，其余组照常
                group_failures.append(f"{','.join(g)}：{type(e).__name__}")
                logger.warning("[coa] 组方案算子失败跳过 sid=%s group=%s: %r",
                               situation_id, g, e)
                continue
            got = r.get("tasks") if isinstance(r, dict) else None
            if isinstance(got, list) and got:
                tasks.extend(got)
                continue
            # 空/畸形：旧契约键识别——算子服务版本陈旧时 HTTP 200 但无 tasks
            # 键（曾致「未返回任务条目」误报，重启算子服务即恢复）
            if isinstance(r, dict) and ("targetPlans" in r or "summary" in r):
                contract_stale = True
                logger.error(
                    "[coa] 方案算子返回旧契约结构（疑似算子服务版本陈旧）"
                    " sid=%s keys=%s", situation_id, list(r)[:8],
                )
            else:
                logger.warning(
                    "[coa] 组方案算子 tasks 空/畸形 sid=%s group=%s resp=%s",
                    situation_id, g,
                    list(r)[:8] if isinstance(r, dict) else type(r).__name__,
                )
    except Exception as e:  # noqa: BLE001 —— 核心永不抛
        logger.warning(
            "[coa] 方案算子不可达 sid=%s elapsed=%.2fs: %r",
            situation_id, time.monotonic() - t0, e,
        )
        await _try_publish_error(situation_id, "处置方案生成失败（方案算子不可达），请稍后重试")
        return f"⚠️ 态势 {situation_id} 方案生成失败（方案算子不可达：{type(e).__name__}）"

    if not tasks:
        if contract_stale:
            msg = "方案算子返回契约不匹配（算子服务疑似运行旧版本，请重启算子服务后重试）"
        elif group_failures:
            msg = f"方案算子调用失败（{group_failures[0][:80]}），请稍后重试"
        else:
            msg = "方案算子未返回任务条目"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ 态势 {situation_id} {msg}"

    # 4. planText 填充：算子输出严格四字段，coa_agent LLM 逐任务总结
    #    （失败/缺项回退模板渲染——行式格式同构，无人平台解析不受影响）
    await _fill_plan_texts(tasks, intent_results, threat_results, situation_id)
    headline = _build_headline(targets)

    # 5. 回填 MySQL
    structured = {"headline": headline, "targetPlans": tasks}
    try:
        if not await update_coa(situation_id, structured):
            logger.warning("[coa] 方案回填未命中行 sid=%s（记录可能已被清理）",
                           situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa] 方案回填失败 sid=%s（不影响下发）",
                       situation_id, exc_info=True)

    # 6. 推送 coa_result 帧（三键；对话/自动入口也推，指挥端同步弹方案框）
    envelope = {"situationId": situation_id, **structured}
    if missing:
        logger.info(
            "[coa] 处置方案已生成下发 sid=%s targets=%d missing=%s elapsed=%.2fs",
            situation_id, len(schema_by_uuid), missing, time.monotonic() - t0,
        )
    else:
        logger.info(
            "[coa] 处置方案已生成下发 sid=%s targets=%d elapsed=%.2fs",
            situation_id, len(schema_by_uuid), time.monotonic() - t0,
        )
    if not await _publish(envelope):
        logger.warning(
            "[coa] 方案帧推送失败（方案已回填 MySQL）sid=%s elapsed=%.2fs",
            situation_id, time.monotonic() - t0,
        )
    brief = plan_brief(structured)
    if brief:
        return f"{summarize_plan(structured)}\n\n方案任务明细：\n{brief}"
    return summarize_plan(structured)


# ============ 快速路径 planText 填充（LLM 总结 → 模板回退） ============


def _build_plan_text_material(
    tasks: list[dict],
    intent_results: dict[str, dict | None],
    threat_results: dict[str, dict | None],
) -> str:
    """planText 总结材料（任务清单四字段 + 逐目标研判摘要行）。"""
    task_lines = [
        f"- key={','.join(t.get('targetUuids') or [])}"
        f" taskType={t.get('taskType')} taskTypeLabel={t.get('taskTypeLabel')}"
        f" equipments={_dump_json(t.get('equipments') or [])}"
        for t in tasks
    ]
    intent_lines = [
        f"- {uid}：{_intent_summary(ir)}" for uid, ir in intent_results.items()
    ]
    threat_lines = [
        f"- {uid}：{_threat_summary(tr)}" for uid, tr in threat_results.items()
    ]
    return "\n\n".join([
        "【任务清单】\n" + "\n".join(task_lines),
        "【研判材料·意图】\n" + ("\n".join(intent_lines) or "（无）"),
        "【研判材料·威胁】\n" + ("\n".join(threat_lines) or "（无）"),
        "请按输出契约逐任务总结 planText（key 原样回传，一个任务一项不重不漏）。",
    ])


async def _fill_plan_texts(
    tasks: list[dict],
    intent_results: dict[str, dict | None],
    threat_results: dict[str, dict | None],
    situation_id: str,
) -> None:
    """逐任务 planText 填充（原地）：LLM 单次总结 → 缺项/整体失败模板回退。

    逐任务粒度回退——LLM 输出 key 命中的用总结文本，缺失的按任务首目标
    研判数据模板渲染；整体失败（异常/超时/校验拒）WARN 后全模板（方案
    必达铁律：planText 永不为空）。回灌失败（态势算子降级）时入参为
    None——入口归一空 dict，材料段降级「（无）」、模板按缺研判渲染。
    """
    intent_results = intent_results or {}
    threat_results = threat_results or {}
    t0 = time.monotonic()
    summaries: dict[str, str] = {}
    err: str | None = None
    try:
        parsed = await ainvoke_plan_texts(
            _build_plan_text_material(tasks, intent_results, threat_results)
        )
        summaries = {p.key: p.planText for p in parsed.plans}
    except PlanAgentError as e:
        err = str(e.detail or e)
        logger.warning(
            "[coa] planText 总结失败回退模板渲染 sid=%s: %s", situation_id, err
        )
    n_llm = 0
    for t in tasks:
        key = ",".join(t.get("targetUuids") or [])
        text = summaries.get(key, "").strip() if key else ""
        if text:
            t["planText"] = text[:600]
            n_llm += 1
        else:
            first = (t.get("targetUuids") or [None])[0]
            t["planText"] = fallback_task_plan_text(
                t, intent_results.get(first), threat_results.get(first)
            )
    # request/response 补全 L1 详情 payload（key=目标组逗号串，回填后的
    # planText 含模板回退文本——点击 plan_text 节点右列 JSON 不再为空）
    recorder.record_span(
        interface="plan_text", name="方案生成智能体",
        agent="plan_agent", stage_no=4,
        ok=err is None and n_llm == len(tasks),
        duration_ms=(time.monotonic() - t0) * 1000,
        input_summary=f"tasks={len(tasks)}",
        output_summary=f"llm={n_llm}/{len(tasks)}",
        request={"task_keys": [",".join(t.get("targetUuids") or []) for t in tasks]},
        response={"plan_texts": {
            ",".join(t.get("targetUuids") or []): t.get("planText") or ""
            for t in tasks
        }},
        error=err,
    )


# ============ 方案生成智能体路径（LLM，suggestions 非空）============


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
    groups: list[list[str]],
    schema_by_uuid: dict[str, dict],
    scenario: dict,
    knowledge: dict,
    intent_results: dict[str, dict | None],
    threat_results: dict[str, dict | None],
    suggestions: str,
    operator_tasks: list[dict] | None = None,
) -> str:
    """智能体八段材料 md（知识图谱/想定/航迹/意图/威胁/指令/算子预案/目标）。

    航迹逐点平铺（t/经纬度/高度/速度——算子同源输入）；意图摘要、威胁
    全量（见 _intent_summary/_threat_summary 取舍注释）。【算子预案参考】
    为确定性规则分配的四字段任务（可优化调整）。【处置目标】按
    组呈现（同组须合并为一个任务项）。
    """
    lines = [f"【防御知识图谱】\n{_dump_json(knowledge)}"]
    lines.append(f"【想定上下文】\n{_dump_json(scenario)}")
    track_lines = []
    for uuid, s in schema_by_uuid.items():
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
    if operator_tasks:
        lines.append(
            "【算子预案参考】（确定性规则分配的参考任务，可结合指令优化调整，"
            "装备必须取自知识库）\n" + _dump_json(operator_tasks)
        )
    goal_lines = [
        "- 目标组（组内协同、共享处置资源额度，须合并为一个任务项）："
        + "、".join(g) if len(g) > 1 else f"- 单目标：{g[0]}"
        for g in groups
    ]
    lines.append("【处置目标】\n" + "\n".join(goal_lines))
    lines.append("请按输出契约生成处置方案 JSON。")
    return "\n\n".join(lines)


def _rectify_task_type_labels(tasks: list) -> None:
    """LLM 输出 taskTypeLabel 确定性纠偏（标签按 taskType 映射重写，
    不允许模型自由发挥；未知 taskType 在 schema Literal 层已被拒）。"""
    for t in tasks:
        label = TASK_TYPE_LABELS.get(t.taskType)
        if label is not None:
            t.taskTypeLabel = label


async def _generate_agent(targets: list[str | list[str]], suggestions: str) -> str:
    """方案生成智能体链（LLM）：材料 → 结构化 tasks → 落库 → 推帧。

    双层 monotonic 计时（LLM 段单独 + 全链），成功 INFO / 失败 WARN 终端
    打印（失败耗时是超时诊断关键）。任何失败 WARN 后**回退 `_generate`**
    """
    t0 = time.monotonic()
    flat = _flatten(targets)
    label = ",".join(flat)

    async def _fallback(reason: str) -> str:
        logger.warning(
            "[coa-agent] %s，回退纯算子链 targets=%s total=%.2fs",
            reason, label, time.monotonic() - t0,
        )
        return await _generate(targets, suggestions)

    # 1~2. 关联态势卡 + 窗口重建（无卡/全 missing 回退算子链——由
    #     _generate 统一返回 ⚠️ 语义）
    situation_id, schema_by_uuid, missing = await _load_card_and_schemas(
        targets, "coa-agent"
    )
    if situation_id is None:
        return await _fallback("无研判态势卡")
    if missing:
        logger.warning(
            "[coa-agent] 目标不在航迹窗口跳过 sid=%s missing=%s",
            situation_id, missing,
        )
    groups = [
        g for g in ([u for u in grp if u in schema_by_uuid]
                    for grp in _as_groups(targets)) if g
    ]
    if not groups:
        return await _fallback("目标均不在航迹窗口")

    # 3. 想定/知识库 + 综合算子一次回灌（_generate 同款：assess_situation
    #    内部逐目标自算意图/威胁，targetSummaries 拆子对象；2N 次 HTTP → 1 次）。
    #    材料口径键恒铺满（值 None → 材料段逐目标「（研判不可得）」行不缺位）；
    #    算子回灌口径过滤 None 值（operator 契约 IntentResult 值非 Optional，
    #    null 值 422——曾因直传含 None 映射致预案参考段隐性丢失，已修正）
    try:
        scenario = await aget_scenario()
        knowledge = await aget_knowledge()
    except Exception as e:  # noqa: BLE001
        return await _fallback(f"想定/知识库不可得: {type(e).__name__}")

    schemas = [schema_by_uuid[u] for g in groups for u in g]
    intent_results: dict[str, dict | None] = {s["uuid"]: None for s in schemas}
    threat_results: dict[str, dict | None] = {s["uuid"]: None for s in schemas}
    try:
        sit = await af_assess_situation(schemas, scenario)
        for s in sit.get("targetSummaries") or []:
            uid = s.get("uuid")
            if uid in intent_results:
                intent_results[uid] = s.get("intent")
                threat_results[uid] = s.get("threat")
    except Exception as e:  # noqa: BLE001 —— 研判材料是增强不是前置条件
        logger.warning("[coa-agent] 综合算子研判降级（材料段标注不可得）: %r", e)
    # 算子回灌口径：滤 None 后空映射归一 None（payload 不带键，operator 全自算）
    ir_clean = {k: v for k, v in intent_results.items() if v} or None
    tr_clean = {k: v for k, v in threat_results.items() if v} or None

    # 3.5 算子预案参考（材料第八段）：确定性规则分配的参考任务（四字段）
    #     注入——LLM 融合算子建议与值班员指令；失败仅 WARN 材料降级无此段
    operator_tasks: list[dict] = []
    try:
        r = await af_plan_generation(
            schemas, scenario, knowledge, ir_clean, tr_clean
        )
        operator_tasks = r.get("tasks") or []
    except Exception as e:  # noqa: BLE001 —— 参考段是增强不是前置条件
        logger.warning("[coa-agent] 算子预案参考获取失败（材料降级无此段）: %r", e)

    # 4. 八段材料 → LLM（LLM 段单独计时——耗时大头，超时诊断关键）
    material = _build_plan_material(
        groups, schema_by_uuid, scenario, knowledge,
        intent_results, threat_results, suggestions, operator_tasks,
    )
    t_llm = time.monotonic()
    try:
        parsed = await ainvoke_plan_agent(material)
    except PlanAgentError as e:
        return await _fallback(
            f"智能体失败（llm={time.monotonic() - t_llm:.2f}s）: {e.detail or e}"
        )
    llm_elapsed = time.monotonic() - t_llm

    # 5. 落库前 taskTypeLabel 确定性纠偏（tasks 契约与算子输出同构，
    #    MySQL 回填同款后写赢）
    _rectify_task_type_labels(parsed.tasks)
    structured = {
        "headline": _build_headline(targets, agent=True),
        "targetPlans": [t.model_dump() for t in parsed.tasks],
    }
    try:
        if not await update_coa(situation_id, structured):
            logger.warning("[coa-agent] 方案回填未命中行 sid=%s（记录可能已被清理）",
                           situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa-agent] 方案回填失败 sid=%s（不影响下发）",
                       situation_id, exc_info=True)

    # 6. 推送 coa_result 帧（headline 含「（智能体）」后缀区分来源）
    envelope = {"situationId": situation_id, **structured}
    if missing:
        logger.info(
            "[coa-agent] 生成成功 targets=%d missing=%s sid=%s llm=%.2fs total=%.2fs",
            len(schemas), missing, situation_id, llm_elapsed, time.monotonic() - t0,
        )
    else:
        logger.info(
            "[coa-agent] 生成成功 targets=%d sid=%s llm=%.2fs total=%.2fs",
            len(schemas), situation_id, llm_elapsed, time.monotonic() - t0,
        )
    if not await _publish(envelope):
        logger.warning(
            "[coa-agent] 方案帧推送失败（方案已回填 MySQL）sid=%s total=%.2fs",
            situation_id, time.monotonic() - t0,
        )
    brief = plan_brief(structured)
    if brief:
        return f"{summarize_plan(structured)}\n\n方案任务明细：\n{brief}"
    return summarize_plan(structured)


async def _try_publish_error(situation_id: str, error: str) -> None:
    """error 帧尽力而为（推送故障不能掩盖业务失败文案）。"""
    if not await _publish({"situationId": situation_id, "error": error}):
        logger.warning("[coa] error 帧推送失败 sid=%s", situation_id)
