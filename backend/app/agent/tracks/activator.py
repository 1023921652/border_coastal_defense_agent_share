"""主控调度定时激活：可配置定时器节拍 + busy-lock（跑不完就跳拍，取最新快照不追旧账）。

为什么定时器 + busy-lock：一轮激活（变体 LLM 决策 + N 目标 × 2 算子 +
态势分析智能体 LLM）耗时可达十余秒，与定时周期同量级；「至多一轮在跑，
拿不到锁即跳拍」——跳拍直接丢积压取最新快照（drop-stale），永远处理当前
态势而非追旧账。

激活链路（经主控调度变体 LLM → 工具）：定时到点且近端有推送 → 本模块 →
_activate_supervisor() → scheduled_agent.ainvoke(【定时研判节拍】) →
run_maritime_round 工具 → ainvoke_maritime()（maritime StateGraph：算子 →
assemble → analyze_node[态势分析智能体 AI 文案] → 每轮必推卡）→ 研判结论
markdown 经工具返回值落入本 thread 历史（ToolMessage，后续激活轮可引用）。
变体 = no-thinking + 共享主控 checkpointer + 仅挂研判轮工具（结构性只能
调研判轮）；研判唯一入口=工具（旧 _run_maritime_round 直调路径已退役，
防双路径）。主控侧 route_to_maritime_consult 只服务值班员主动询问，与本
自动链路互不影响。

多 worker 防重复（锁自 subscriber.py 迁入）：Redis SET NX
tracks:subscriber_lock，拿不到锁的进程降级 passive（只入队不研判）。
锁操作全部 Lua 原子 acquire-or-keep（锁归我 → 续期；不归 → NX 抢）；
每拍续期天然覆盖周期维护。锁 TTL 须 > 2×interval（续期失败后其它
worker 接管窗口），故 max(90, interval*3)。

主控调度变体实例：后台 task 无 Request 拿不到 app.state——lifespan 装配完经
set_scheduled_agent() 注入模块级引用（本模块激活用；构建失败注入 None，
激活跳拍）。

异常铁律：except Exception 全捕 WARN——后台 task 里 HTTPException 无意义，
绝不阻塞下一拍。

直连研判循环（run_maritime_direct_loop，现行链路）：替代定时激活链压低
整轮推送耗时——不经主控调度变体 LLM、不跑 maritime StateGraph Send
fanout，关键路径只剩 1 次综合态势算子 HTTP（不传 intents/threats，算子
内部逐目标自算，纯函数毫秒级）+ 态势智能体 LLM；推卡（串行锁互斥防取号
互踩）/ auto-coa / 双回写 / 记忆滑窗全部后台化。旧定时激活链
（run_supervisor_timer + 调度变体 + run_maritime_round 工具）全部保留，
lifespan 装配处一行切换随时回退。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

# busy-lock：保护对象 = 单拍激活全程（变体决策 + 工具内研判 + 记忆滑窗），
# 同步 await 天然防重入；拿不到 = 上一拍未完成 → 跳拍 drop-stale
_activate_lock = asyncio.Lock()

# 近端推送活跃闸：subscriber 最近一次成功入队的时间戳（time.monotonic()）。
# 0.0 = 进程启动后尚未收到任何包 → 首轮定时器必跳过（无数据不跑）。
# 跨任务无锁安全：subscriber 收包与定时器同在事件循环单线程，读写无竞争。
_last_push_ts: float = 0.0


def mark_push_received() -> None:
    """subscriber 成功 append_batch 后调用：刷新近端推送时间戳。

    吞一切异常只 WARN——收包热路径，故障不能阻塞入队
    （ts 旧化只会导致定时器跳拍，比阻塞 subscriber 入队安全得多）。
    """
    global _last_push_ts
    try:
        _last_push_ts = time.monotonic()
    except Exception:
        logger.warning(
            "[activator] mark_push_received 失败（忽略，下一拍自然恢复）",
            exc_info=True,
        )

_LOCK_KEY = "tracks:subscriber_lock"
# TTL 须 > 2×interval（续期周期 = interval；崩溃后其它 worker 接管窗口）
_LOCK_TTL_SEC = max(30, int(settings.tracks_supervisor_activation_interval_sec * 3))
_WORKER_ID = f"pid{os.getpid()}-{time.time():.0f}"

# acquire-or-keep：锁归本进程 → 原子续期返回 1；不归 → SET NX 抢（抢到返回 OK，失败返回 nil）。
# 必须整体 Lua 原子：拆成「GET 判归我 + SET 覆盖」两条命令时，中间锁恰好过期被
# 其它 worker 抢走会被盲目覆盖 → 双 active。
_ACQUIRE_OR_KEEP_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] "
    "then redis.call('set', KEYS[1], ARGV[1], 'ex', ARGV[2]) return 1 end "
    "return redis.call('set', KEYS[1], ARGV[1], 'nx', 'ex', ARGV[2])"
)

# 释放锁：value 比对一致才删（Lua 原子，防 TTL 过期后误删他人的 key；与 voice.py _RELEASE_SEM_LUA 同款）
_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] "
    "then return redis.call('del', KEYS[1]) else return 0 end"
)

# lifespan 注入的主控调度变体引用（本模块定时激活用；no-thinking + 仅挂
# 研判轮工具 + 共享主控 checkpointer——见模块 docstring）
_scheduled_agent_ref = None


def set_scheduled_agent(agent) -> None:
    """lifespan 装配完调度变体后注入；构建失败传 None（激活跳过）。"""
    global _scheduled_agent_ref
    _scheduled_agent_ref = agent


def get_scheduled_agent():
    """取 lifespan 注入的调度变体引用（未装配为 None）。"""
    return _scheduled_agent_ref


async def _acquire_worker_lock() -> bool:
    """acquire-or-keep：锁归我 → 续期；不归 → NX 抢（全程原子）。"""
    try:
        ok = await str_redis_client.eval(
            _ACQUIRE_OR_KEEP_LUA, 1, _LOCK_KEY, _WORKER_ID, _LOCK_TTL_SEC
        )
        return bool(ok)
    except Exception:
        # Redis 拿锁失败不阻止本进程研判（订阅本身还要靠 Redis，真挂了订阅循环自己重连）
        logger.warning("[activator] worker 锁获取失败，按 active 运行", exc_info=True)
        return True


async def _maintain_worker_lock(active: bool) -> bool:
    """每拍锁维护，返回最新 active 状态。

    - active + 锁仍归我 → 续期保活
    - active + 锁易主   → 立即降级 passive（防与新持有者双 active 双跑研判）
    - passive + 抢到锁 → 升级 active（持有者崩溃/退出的接管路径）
    - Redis 异常        → 维持现状（抖动不误降级 active）
    """
    try:
        ok = await str_redis_client.eval(
            _ACQUIRE_OR_KEEP_LUA, 1, _LOCK_KEY, _WORKER_ID, _LOCK_TTL_SEC
        )
    except Exception:
        logger.warning(
            "[activator] worker 锁维护失败（维持 active=%s）", active, exc_info=True
        )
        # reids异常维持现状
        return active
    if active and not ok:
        logger.warning("[activator] worker 锁已易主，降级 passive（只入队不研判）")
        return False
    if not active and ok:
        logger.info("[activator] 抢到 worker 锁，升级 active（恢复研判）")
        return True
    return active


async def _release_worker_lock() -> None:
    """退出时释放锁（Lua 原子比对删除——GET 后锁恰好过期被他人抢走时防误删）。"""
    try:
        await str_redis_client.eval(_RELEASE_LOCK_LUA, 1, _LOCK_KEY, _WORKER_ID)
    except Exception:
        pass


# 定时激活指令：节拍消息要求立即调研判轮工具并压制收尾输出（三处强化之一
# ——另两处：SCHEDULED_AGENT_SYSTEM_PROMPT / 工具 docstring）
_ACTIVATION_PROMPT = (
    "【定时研判节拍 {ts}】请立即调用 run_maritime_round 工具执行本轮海防研判。"
    "工具返回后不要输出任何内容、不要调用其他工具，直接结束本轮。"
)


def _activation_messages(final: Any) -> tuple[str | None, str | None, dict | None]:
    """末条非空 AIMessage（变体收尾轮文本——常被 _ACTIVATION_PROMPT 压制为
    None）、末条非空 ToolMessage（run_maritime_round 返回的研判结论 md）与
    带 tool_calls 的 AIMessage（变体决策轮发起工具调用——content 通常为空，
    核心信息是 tool_calls，取首条组装 {name, args}）。

    span 对话面 flat 的 AIMessage / AIMessageToolCall / ToolMessage 三键与
    output_summary 回退链（AI 优先、工具回退、note 兜底）的共同取材源；
    content 非 str（多模态 list 等）跳过；超长由 recorder
    _truncate(·, 384) 自动截断。与收尾轮无冲突：决策轮 content 通常为空
    串，末条非空取数天然跳过；getattr 防御旧 checkpoint 消息缺属性。
    """
    msgs = (final or {}).get("messages") or []
    ai_text = None
    for m in reversed(msgs):
        if isinstance(m, AIMessage) and isinstance(m.content, str) and m.content.strip():
            ai_text = m.content
            break
    tool_text = None
    for m in reversed(msgs):
        if isinstance(m, ToolMessage) and isinstance(m.content, str) and m.content.strip():
            tool_text = m.content
            break
    tool_call: dict | None = None
    for m in reversed(msgs):
        # 变体仅挂 run_maritime_round 一工具且节拍指令强制单工具调用——
        # 常态恰一条；多余 tool_calls 极端罕见不记录
        calls = getattr(m, "tool_calls", None)
        if isinstance(m, AIMessage) and calls:
            tc = calls[0]
            tool_call = {"name": tc.get("name"), "args": tc.get("args")}
            break
    return ai_text, tool_text, tool_call


async def _activate_supervisor() -> None:
    """激活主控调度变体：HumanMessage 指令 → run_maritime_round 工具 → 空输出收尾。

    整体耗时日志（成功 INFO / 失败 WARN 均带 elapsed——覆盖变体决策 + 工具内
    研判全程）；LLM 调用前先落 supervisor_activation_start 开工叙事 span
    （duration 0，请求期即切新轮锚点，见 alatest_round_outputs）；
    supervisor_activation span（finally 收尾）承载 L1「Ⅰ 主控智能体」阶段
    真实 duration 与对话面参数详情（flat 平铺五消息键，按真实对话时序）：
    SystemMessage=调度变体系统提示 / HumanMessage=激活指令全文 /
    AIMessageToolCall=决策轮发起的工具调用 {name, args} / ToolMessage=
    研判轮工具返回的结论 md / AIMessage=变体收尾文本（压制时 None），
    另带 trigger/thread_id 元属性；
    output_summary（列表 tooltip 用）按回退链取 AI→工具→note；
    尾部滑窗裁剪 supervisor-timer（与下拍互斥——调用方持有 _activate_lock）。
    """
    # 延迟 import：后台 task 模块面最小化（usage_scope / propagate /
    # trace 三件套 / 滑窗 / 调度变体系统提示）
    from app.agent.llm.token_usage import usage_scope
    from app.agent.main import SCHEDULED_AGENT_SYSTEM_PROMPT, SUPERVISOR_TIMER_THREAD_ID
    from app.agent.subagent._shared import (
        prune_thread_memory,
        propagate_tenant_context_from_config,
    )
    from app.core.time import now_bj_naive
    from app.trace import context as trace_context
    from app.trace import recorder

    agent = get_scheduled_agent()
    if agent is None:
        logger.info("[activator] 调度变体未装配，本拍跳过")
        return
    t0 = time.monotonic()
    ts = now_bj_naive().strftime("%H:%M:%S")
    # 历轮研判结论以 ToolMessage 存于本 thread 历史，激活轮可直接引用
    # （与值班员对话 supervisor-consult 分离，两 thread 互不读写）
    thread_id = SUPERVISOR_TIMER_THREAD_ID
    config = {
        "configurable": {
            "thread_id": thread_id,
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        # 后台 LLM 铁律：防 handler 泄漏（偏好总结同款——ensure_config 会从
        # contextvar 继承主 run 的 SSE handler，必须显式清空）
        "callbacks": [],
    }
    trace_id = trace_context.new_trace_id("supervisor-activation")
    token = trace_context.set_trace(trace_id)
    prompt_text = _ACTIVATION_PROMPT.format(ts=ts)
    # 激活开工叙事 span（LLM 调用前即落库）：请求期（秒级网络延迟）在 W1 矩阵
    # 有即时表征——轮首锚点（alatest_round_outputs 优先取本 span）随本 span
    # flush 即切新轮，Ⅰ 显「LLM 请求中」脉冲、Ⅱ graph 未开工恒灰，主控
    # LLM 延迟真实可见（此前请求期 pipeline 锚上一轮满格绿、延迟零表征）。
    # 瞬时叙事动作（duration 0，与 supervisor_dispatch 同范式）；ok 默认
    # True——激活动作已真实发生，LLM 失败由收尾 supervisor_activation
    # ok=False 承载
    recorder.record_span(  # 纯内存永不抛
        interface="supervisor_activation_start", name="激活主控调度智能体",
        agent="supervisor", stage_no=1, trace_id=trace_id, duration_ms=0.0,
        input_summary=prompt_text, output_summary="调度变体 LLM 决策中",
        attributes={"trigger": "timer", "thread_id": thread_id},
    )
    ok, note = True, "ok"
    err_text: str | None = None
    final: dict | None = None
    try:
        async with usage_scope(
            user_id=settings.tracks_system_user_id,
            tenant_id=settings.tracks_system_tenant_id,
        ), propagate_tenant_context_from_config(config):  # 后台 task 无租户上下文铁律
            final = await asyncio.wait_for(
                agent.ainvoke(
                    # 输入必须是 state dict（langgraph 图输入契约，裸 messages
                    # list 会触发 InvalidUpdateError——与 consult/situation_agent
                    # 调用范式一致）
                    {"messages": [HumanMessage(content=prompt_text)]},
                    config=config,
                ),
                timeout=settings.tracks_supervisor_activation_timeout_sec,
            )
        logger.info(
            "[activator] 主控激活完成 elapsed=%.1fs trace=%s",
            time.monotonic() - t0, trace_id,
        )
    except Exception as e:  # noqa: BLE001 —— 绝不阻塞下一拍
        ok, note = False, type(e).__name__
        err_text = f"{type(e).__name__}: {e}"
        logger.warning(
            "[activator] 主控激活失败（下一拍自然重试）elapsed=%.1fs %s: %s",
            time.monotonic() - t0, type(e).__name__, e,
        )
    finally:
        trace_context.reset_trace(token)
        # 对话面五取材：系统提示 / 激活指令 / 决策轮工具调用 / 研判轮工具
        # 返回 md / 收尾 AI 文本（压制为常态）——键序即对话时序显示序
        ai_text, tool_text, tool_call = _activation_messages(final)
        recorder.record_span(  # 纯内存永不抛（既有保证）
            interface="supervisor_activation", name="周期性激活主控调度智能体",
            agent="supervisor", stage_no=1, trace_id=trace_id, ok=ok,
            duration_ms=(time.monotonic() - t0) * 1000,
            input_summary=prompt_text,
            output_summary=ai_text or tool_text or note,
            flat={
                "SystemMessage": SCHEDULED_AGENT_SYSTEM_PROMPT,
                "HumanMessage": prompt_text,
                "AIMessageToolCall": tool_call,  # {"name": "run_maritime_round", "args": {...}}；无则 None
                "ToolMessage": tool_text,
                "AIMessage": ai_text,
                "trigger": "timer",
                "thread_id": thread_id,
            },
            error=err_text,
        )
    # 每拍激活 3~5 条（节拍 Human + 工具返回 ToolMessage + 收尾 AI），无界
    # 累积拖慢全量加载——超上限按完整轮删最老消息；失败仅 WARN（记忆裁剪
    # 绝不阻塞节拍）
    await prune_thread_memory(
        agent, thread_id, limit=settings.tracks_supervisor_memory_max_messages
    )


async def run_supervisor_timer() -> None:
    """lifespan 后台 task 入口：定时器节拍驱动主控调度变体；永不正常返回。

    每拍四道闸（顺序敏感：便宜的在前）：
    ① 总开关关闭 → 跳过（只入队不研判）
    ② worker 锁维护失败/易主 → passive 跳过（多 worker 防双跑）
    ③ 近端推送活跃闸：近 tracks_push_fresh_sec 秒 subscriber 无收包 → 跳过
      （窗口 300s TTL 太粗，剧本停推后最长 5 分钟仍白跑 LLM；近端活跃
      判定停推即秒级静默，恢复推送即下一拍复活）
    ④ busy-lock 占用 → 跳拍 drop-stale（上一拍激活未完成，取最新快照不追旧账）
    """
    # 配置防呆警示：fresh 闸窗口 > 定时周期时，仅当恰好在周期内收包才放行
    # （语义近似窗口非空闸，不阻断运行——调参责任在运维）
    if settings.tracks_push_fresh_sec > settings.tracks_supervisor_activation_interval_sec:
        logger.warning(
            "[activator] tracks_push_fresh_sec=%.1f > interval=%.1f："
            "闸③退化为周期内偶发放行，建议调小 fresh 或调大 interval",
            settings.tracks_push_fresh_sec, settings.tracks_supervisor_activation_interval_sec,
        )
    active = await _acquire_worker_lock()
    if not active:
        logger.info("[activator] worker 锁被占，降级 passive（只入队不研判）")
    try:
        while True:
            await asyncio.sleep(settings.tracks_supervisor_activation_interval_sec)
            if not settings.tracks_auto_activation_enabled:
                continue
            active = await _maintain_worker_lock(active)
            if not active:
                continue
            # 指控近*秒内不推送数据也不研判
            if time.monotonic() - _last_push_ts > settings.tracks_push_fresh_sec:
                continue
            if _activate_lock.locked():
                logger.info("[activator] 跳拍：上一拍激活未完成（丢弃过时航迹，取最新快照）")
                continue
            async with _activate_lock:
                await _activate_supervisor()
    finally:
        # 唯一的锁释放点：任务取消（Lua 比对本进程 WORKER_ID，锁已易主则 no-op）
        await _release_worker_lock()


# ============ 直连研判循环（现行链路，见模块 docstring） ============

# 推卡串行锁：后台推卡任务互斥——防并发 new_situation_id 取同号 upsert 互踩、
# 防乱序推卡；主循环只 create_task 不 await 锁，零阻塞
_PUSH_SERIAL_LOCK = asyncio.Lock()

# 直连循环后台任务集（推卡 / auto-coa，防 GC；done_callback 记异常）
_DIRECT_BG_TASKS: set[asyncio.Task] = set()


def _on_direct_bg_done(task: asyncio.Task) -> None:
    _DIRECT_BG_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[direct] 直连研判后台任务异常", exc_info=task.exception())


async def _direct_round() -> int:
    """单轮直连研判：综合态势算子（两参直连，内部自算意图/威胁）→ matrix →
    态势智能体 LLM → 推卡/auto-coa 后台化。返回本轮研判目标数（0=空窗未打轮）。

    关键路径 = 算子 HTTP + 智能体 LLM（四段耗时日志行之一在其中两条）；
    OperatorError → 全降级继续本轮（matrix 全 failed + fallback_synthesis，
    card 必推/链路不断档——镜像旧链 assemble_node 降级链）；非 OperatorError
    冒泡给外层闸④（WARN 丢本轮无卡，与旧链「只捕 OperatorError」语义一致）。
    每轮自建 trace 锚点（后台推卡/回写任务按 PEP 567 复制 context 自动挂靠）。
    """
    # 延迟 import 断环（activator → maritime/situation 各包不回指 tracks）
    from app.agent.subagent.maritime.assembly import (
        assemble_and_publish,
        build_card_targets,
        build_matrix_from_summaries,
        fallback_synthesis,
    )
    from app.agent.subagent.maritime.graph import maybe_auto_coa
    from app.agent.subagent.situation_agent.agent import ainvoke_situation_agent
    from app.agent.tool._shared.exceptions import OperatorError
    from app.agent.tool._shared.operators import (
        af_assess_situation,
        research_targets_from_snap,
    )
    from app.agent.tracks.window import track_registry
    from app.c2.client import aget_scenario
    from app.core.time import now_bj_aware
    from app.trace import context as trace_context
    from app.trace import recorder

    t0 = time.perf_counter()
    snap = await track_registry.snapshot()
    targets = research_targets_from_snap(snap)
    if not targets:
        return 0

    trace_id = "maritime-direct-" + now_bj_aware().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    token = trace_context.set_trace(trace_id)

    def _round_span(ok: bool, error: Exception | None = None) -> None:
        """研判轮次 root span（镜像 maritime/service._record_round；sid 由推卡
        任务内的 maritime_analyze span 承载——推卡后台化后 round 收尾时卡未生成）。"""
        recorder.record_span(
            interface="maritime_round", name="主控研判轮次", agent="research", stage_no=2,
            ok=ok, duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=f"时间窗 {len(targets)} 目标",
            output_summary="直连轮完成" if ok else None,
            attributes={"trigger": "direct"},
            error=str(error) if error else None,
        )

    try:
        try:
            # 阶段Ⅰ 航迹窗口 span（镜像 graph.prepare_node——L1 树对应行结构稳定）
            recorder.record_span(
                interface="tracks_window", name="航迹窗口快照", agent="research", stage_no=1,
                ok=True, duration_ms=0.0,
                input_summary="；".join(f"{tid}:{len(pts)}点" for tid, pts in snap.items()),
                output_summary=f"组装 {len(targets)} 个 TargetSchema",
                request={"snapshot": snap},
                attributes={"target_ids": [t["uuid"] for t in targets]},
            )
            # 想定上下文预取（进程级缓存命中零成本，恒打 span 保 L1 树有数据）
            scenario = await aget_scenario() or {}
            recorder.record_span(
                interface="scenario_context", name="想定上下文拉取",
                agent="research", stage_no=2, ok=True, duration_ms=0.0,
                input_summary="预取海防想定（c2 / 本地兜底）",
                output_summary=str(scenario.get("name") or "海防想定"),
                response=scenario,
            )
            # 综合态势算子：只传 schemas + scenario——算子内部逐目标自算
            # 意图/威胁（纯函数毫秒级），替代旧链 intent/threat 两层 Send fanout
            schemas = [t["schema"] for t in targets]
            t_op = time.perf_counter()
            synthesis = await af_assess_situation(schemas, scenario)
            logger.info("综合态势算子耗时%.3f", time.perf_counter() - t_op)
            summaries = synthesis.get("targetSummaries") or []
            matrix = build_matrix_from_summaries(targets, synthesis)
        except OperatorError as e:
            logger.warning("[direct] 态势算子降级（全降级推卡，链路不断档）：%s", e)
            matrix = build_matrix_from_summaries(targets, {})
            synthesis = fallback_synthesis(matrix)
            summaries = []

        # 威胁收敛、态势装配开始前——叙事上正是激活态势分析智能体的时刻
        # （镜像 graph._record_activate，降级目标如实入档）
        ok_tids = [t for t, m in matrix.items() if m.get("status") == "ok"]
        fail_tids = [t for t in matrix if t not in ok_tids]
        recorder.record_span(
            interface="activate_situation_agent", name="激活态势分析智能体",
            agent="research", stage_no=2, duration_ms=0.0,
            input_summary=f"移交 {len(ok_tids)}/{len(matrix)} 目标",
            output_summary="激活态势分析智能体",
            request={"assessed_targets": sorted(ok_tids),
                     "degraded_targets": sorted(fail_tids)},
        )
        # position 数据源：卡片 targets 位置取窗口最新增量点（targets_meta）
        targets_meta = {t["uuid"]: t for t in targets}
        # 态势智能体 LLM（关键路径大头；回写/滑窗在内部 defer 后台执行，
        # 失败 None → headline 模板降级，语义与旧链一致）
        agent_result = await ainvoke_situation_agent(
            matrix, synthesis, defer_epilogue=True
        )

        # 推卡后台任务：串行锁互斥；耗时打点含取号+落库+c2 POST 整段；
        # maritime_analyze span（ai 产出/降级 + sid）在此承载
        async def _push_card() -> None:
            async with _PUSH_SERIAL_LOCK:
                t_push = time.perf_counter()
                card, _md = await assemble_and_publish(
                    matrix=matrix,
                    card_targets=build_card_targets(matrix, summaries, targets_meta),
                    synthesis=synthesis,
                    agent_result=agent_result,
                )
                logger.info("态势卡推送耗时%.3f", time.perf_counter() - t_push)
                recorder.record_span(
                    interface="maritime_analyze", name="态势综合·研判收尾",
                    agent="research", stage_no=3, ok=True,
                    duration_ms=(time.perf_counter() - t_push) * 1000,
                    input_summary=f"globalLevel={synthesis.get('globalThreatLevel') or '-'}",
                    output_summary=(
                        f"ai={'产出' if agent_result else '降级模板'}"
                        f" sid={card.get('situationId') or '-'}"
                    ),
                    task_id=card.get("situationId"),
                )

        for coro in (_push_card(), maybe_auto_coa(matrix)):
            task = asyncio.create_task(coro)
            _DIRECT_BG_TASKS.add(task)
            task.add_done_callback(_on_direct_bg_done)

        logger.info(
            "[direct] 直连研判轮完成：目标 %d，全程耗时 %.3fs",
            len(targets), time.perf_counter() - t0,
        )
        _round_span(True)
        return len(targets)
    except Exception as e:  # noqa: BLE001 —— 冒泡给闸④，此处仅补记错误轮 span
        _round_span(False, e)
        raise
    finally:
        trace_context.reset_trace(token)


async def run_maritime_direct_loop() -> None:
    """lifespan 后台 task 入口：直连研判循环（现行链路）；永不正常返回。

    每轮四道闸（与 run_supervisor_timer 同款，便宜的在前）：
    ① 总开关关闭 → 退避睡眠（只入队不研判）
    ② worker 锁维护失败/易主 → passive 退避（多 worker 防双跑，语义不变）
    ③ 近端推送活跃闸：近 tracks_push_fresh_sec 秒无收包 → 退避睡眠
      （活跃时零等待直连下一轮——节拍 = 上一轮关键路径耗时，无定时周期）
    ④ 单轮异常全捕 WARN 继续（循环永不被单轮失败杀死）；空窗轮（研判目标
      为 0，如全友方）退避防热转
    """
    active = await _acquire_worker_lock()
    if not active:
        logger.info("[direct] worker 锁被占，降级 passive（只入队不研判）")
    try:
        while True:
            if not settings.tracks_auto_activation_enabled:
                await asyncio.sleep(settings.tracks_direct_loop_idle_sec)
                continue
            active = await _maintain_worker_lock(active)
            if not active:
                await asyncio.sleep(settings.tracks_direct_loop_idle_sec)
                continue
            # 指控近端不推送数据也不研判（秒级静默，恢复推送下一轮复活）
            if time.monotonic() - _last_push_ts > settings.tracks_push_fresh_sec:
                await asyncio.sleep(settings.tracks_direct_loop_idle_sec)
                continue
            try:
                n = await _direct_round()
                await asyncio.sleep(10)
            except Exception:  # noqa: BLE001 —— 绝不阻塞下一轮
                logger.warning("[direct] 直连研判轮失败（下一轮自然重试）", exc_info=True)
                continue
            if n == 0:
                await asyncio.sleep(settings.tracks_direct_loop_idle_sec)
    finally:
        # 唯一的锁释放点：任务取消（Lua 比对本进程 WORKER_ID，锁已易主则 no-op）
        await _release_worker_lock()
