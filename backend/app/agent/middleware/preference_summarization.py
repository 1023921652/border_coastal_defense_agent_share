"""偏好总结中间件：水位触发后台 LLM 总结 + checkpoint 裁剪。

对齐官方 SummarizationMiddleware（langchain/agents/middleware/summarization.py）
的裁剪机制，但语义不同：官方做「对话内容摘要替换旧消息」，本中间件做
「用户偏好画像提取」——总结结果写 per-user md 档案（跨线程持久），而非
作为 summary 消息留在 checkpoint 里。

裁剪机制照抄官方三段（源码已核实）：
- RemoveMessage(id=REMOVE_ALL_MESSAGES) + 重加保留消息（官方 L399-405）：
  add_messages reducer 先清空再追加，保留消息带原 id 重加，幂等
- _find_safe_cutoff_point 安全切点（官方 L762-796）：切点落在 ToolMessage
  时回溯到持有对应 tool_calls 的 AIMessage 前移切点——绝不拆散
  AIMessage(tool_calls)/ToolMessage 配对（拆散触发 OpenAI 400）
- _ensure_message_ids（官方 L729-734）：裁剪前给无 id 消息补 uuid4

水位机制（thread_id = user_id 每用户单线程，无「新对话」硬边界）：
- state.pref_last_summarized_count = 上次总结时已处理的用户消息数（随
  checkpoint 持久化）；每满 user_prefs_summarize_threshold 条新用户消息
  触发一次增量 merge
- 触发时同步返回裁剪更新；后台任务异步调 LLM（绝不阻塞 model call）
- 裁剪后水位重对齐到保留后缀的 HumanMessage 数：否则裁剪后剩余 user 数
  可能小于水位，`剩余 - 水位 < 阈值` 恒假 → 计数漂移（下次触发要等更多）

铁律：任何失败只 WARN 降级，绝不阻塞聊天主链路；后台总结不计入用户
token 统计（no_usage_metering）。
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from app.agent.llm.token_usage.collector import no_usage_metering
from app.agent.user_preferences.store import PreferenceStore
from app.core.config import settings

logger = logging.getLogger("user_preferences")

# 落盘硬上限（字符）：prompt 的「400 字」是软约束，代码层硬截断防 LLM
# 失控输出把 SystemMessage 撑爆 / 档案逐轮膨胀。与 PUT 端点 413 校验
# 同读 settings.user_prefs_max_chars（单一上限来源，env 可调）
_MAX_PREFS_CHARS = max(100, min(8000, int(settings.user_prefs_max_chars)))

# 单条消息喂给总结 LLM 的截断长度（字符，防单条超长刷屏）
_MAX_MSG_CHARS = 1000

# 系统回写消息标记（additional_kwargs 键）：研判链经 aupdate_state 注入
# supervisor-consult 的问答对不是值班员对话——偏好水位/总结窗口必须排除，
# 否则画像被研判材料污染（曾出事故：研判材料 15s/轮回写 150s 内冲满阈值，
# 画像被学成研判智能体行为特征并复述进主控回答）。写侧 situation_agent
# 延迟 import 本常量（本模块不 import 任何 subagent，无环）
PREF_EXCLUDE_FLAG = "ba_system_writeback"


_SUMMARIZE_PROMPT = """你是边海空防智能助手的用户偏好分析器。把【现有偏好档案】与【最近对话增量】合并成一份精炼的用户偏好档案；档案将注入助手的 SystemMessage，使助手越用越懂这位用户。

合并规则：
- 只保留跨会话稳定、可复用的偏好信号；旧档案中仍成立的条目保留（可压缩措辞）
- 新对话与旧档案冲突时以新对话为准（偏好会演变）
- 丢弃一次性态势事实（某目标某刻坐标/航速、某次查询结果）、瞬时数据、闲聊
- 严禁编造：只写有对话证据支撑的偏好，无证据的段落整体省略

输出结构（纯 markdown，空段省略）：
## 角色与职责
岗位/职能信号（指挥值班、雷达运维、态势分析、参谋等），仅在有明确依据时记录
## 关注域与装备
侧重域（海域/空域/边域）与常用装备类型（雷达/AIS/ADS-B/光电/声呐）
## 业务习惯
高频业务（目标查询/威胁评估/应急响应/态势研判/文档检索）、常用时间窗、关注防区与目标类型
## 语言与格式
详略偏好、军事术语规范度、报告格式偏好（表格/要点）、时间与坐标格式
## 其他

硬性约束：
- 不记录涉密数值、凭据、完整坐标序列等敏感明细，只记「偏好」本身
- 全文不超过 400 字；直接输出 markdown 正文，不要代码块包裹"""


def _clamp(v: int, low: int, high: int) -> int:
    return max(low, min(high, int(v)))


def _content_to_text(content: Any) -> str:
    """消息 content 归一化为纯文本：str 直接用；list 取 text part 拼接。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text", "")))
        return "\n".join(p for p in parts if p)
    return ""


class PreferenceSummarizationMiddleware(AgentMiddleware):
    """满阈值用户消息触发后台偏好总结 + 同步裁剪 checkpoint。"""

    def __init__(
        self,
        store: PreferenceStore,
        get_llm_fn: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._store = store
        self._get_llm_fn = get_llm_fn  # None = 惰性取默认（触发时才解析 provider）
        # 全局后台任务集：防 GC + done 自动清理（照抄 _deferred_persist 范式）
        self._bg_tasks: set[asyncio.Task] = set()
        # 总结并发上限：防多用户同时触发总结风暴挤占 provider 配额；
        # Python 3.10+ Semaphore 惰性绑定 loop，构造期无 event loop 也安全
        from app.core.config import settings
        self._semaphore = asyncio.Semaphore(
            _clamp(settings.user_prefs_max_concurrent_summaries, 1, 8)
        )

    # ============ 裁剪算法（纯函数，可独立单测）============

    @staticmethod
    def _ensure_message_ids(messages: list) -> None:
        """无 id 消息补 uuid4（照抄官方 L729-734；add_messages reducer 依赖 id）。"""
        for msg in messages:
            if msg.id is None:
                msg.id = str(uuid.uuid4())

    @staticmethod
    def _find_safe_cutoff_point(messages: list, cutoff_index: int) -> int:
        """安全切点（照抄官方 L762-796）：不拆散 AI(tool_calls)/Tool 配对。

        切点落在 ToolMessage 上 → 收集连续 ToolMessage 的 tool_call_ids →
        回溯到持有对应 tool_calls 的 AIMessage，切点前移到该 AI 消息（整对保留）；
        找不到匹配 AI（孤儿，OrphanToolCallSanitizer 会另处理）→ 前进跳过
        ToolMessages 防孤立 tool 响应。
        """
        if cutoff_index >= len(messages) or not isinstance(messages[cutoff_index], ToolMessage):
            return cutoff_index

        tool_call_ids: set[str] = set()
        idx = cutoff_index
        while idx < len(messages) and isinstance(messages[idx], ToolMessage):
            tool_msg = messages[idx]
            if tool_msg.tool_call_id:
                tool_call_ids.add(tool_msg.tool_call_id)
            idx += 1

        for i in range(cutoff_index - 1, -1, -1):
            msg = messages[i]
            if isinstance(msg, AIMessage) and msg.tool_calls:
                ai_tool_call_ids = {tc.get("id") for tc in msg.tool_calls if tc.get("id")}
                if tool_call_ids & ai_tool_call_ids:
                    return i
        return idx

    @classmethod
    def _compute_trim(cls, messages: list, keep: int) -> Tuple[int, list]:
        """计算裁剪：返回 (切点索引, 保留后缀)。切点 0 = 不裁剪。

        在官方 ToolMessage 回溯之上再加一道 HumanMessage 轮次边界兜底：
        保留后缀从一条用户消息开始（天然整轮），避免从 AI 消息中途开窗。
        """
        if not messages:
            return 0, messages
        cls._ensure_message_ids(messages)
        if len(messages) <= keep:
            return 0, messages

        target = len(messages) - keep
        cutoff = cls._find_safe_cutoff_point(messages, target)
        # keep=0 等边界：cutoff 可能 >= len（官方语义为全裁）；本实现要求保留
        # 后缀非空，clamp 到最后一条
        cutoff = min(cutoff, len(messages) - 1)
        # 兜底：从 cutoff 往前找最近 HumanMessage（整轮边界）；找不到 → 0 不切
        for i in range(cutoff, -1, -1):
            if isinstance(messages[i], HumanMessage):
                cutoff = i
                break
        else:
            return 0, messages
        if cutoff <= 0:
            return 0, messages
        return cutoff, messages[cutoff:]

    # ============ 触发与裁剪（before_model hook）============

    async def abefore_model(self, state: dict, runtime: Any) -> Optional[Dict[str, Any]]:
        # 触发路径零 IO await：全部纯同步内存操作（flag / 身份 / 水位比较 /
        # try_acquire / 截窗切片 / create_task O(1) / _compute_trim 微秒级），
        # 绝不给 main agent 的 model call 增加延迟；old_md 读取在 bg task 内
        from app.core.config import settings

        if not settings.user_prefs_enabled:
            return None
        # 身份解析复用注入中间件（contextvar 主 + state 兜底）
        from app.agent.middleware.preference_injection import _resolve_identity

        identity = _resolve_identity(state)
        if identity is None:
            return None
        eid, uid = identity

        messages = state.get("messages") or []
        # 系统回写消息（研判注入等）不算值班员对话：水位只计真实 user 消息
        user_count = sum(
            1 for m in messages
            if isinstance(m, HumanMessage)
            and not (m.additional_kwargs or {}).get(PREF_EXCLUDE_FLAG)
        )
        watermark = state.get("pref_last_summarized_count")
        watermark = 0 if watermark is None else int(watermark)
        if watermark > user_count:
            # 存量污染自愈：过滤口径变更前水位按含系统回写消息的计数推进
            # （如 40 > 过滤后 user_count 4）→ 差值恒负永不触发总结的死锁。
            # 写回修正水位（跳过混着回写消息的这批存量窗口——总结无价值），
            # 后续新对话按新口径正常攒阈值
            return {"pref_last_summarized_count": user_count}
        threshold = _clamp(settings.user_prefs_summarize_threshold, 3, 100)
        if user_count - watermark < threshold:
            return None

        # 同用户已有总结在跑 → 跳过（水位不推进也不丢：下次阈值再触发）
        if not self._store.try_acquire(eid, uid):
            return None

        try:
            # 增量窗口：最近 window_max 条 Human/AI 消息（快照按值传入 bg，
            # 不受本次返回的裁剪更新影响）；系统回写问答对（带 PREF_EXCLUDE_FLAG
            # 标记）整对排除——研判材料/结论都不是值班员对话证据
            window = _clamp(settings.user_prefs_window_max, 10, 200)
            recent = [
                m for m in messages
                if isinstance(m, (HumanMessage, AIMessage))
                and not getattr(m, "tool_calls", None)  # HumanMessage 无该属性
                and not (m.additional_kwargs or {}).get(PREF_EXCLUDE_FLAG)
            ][-window:]
            task = asyncio.create_task(
                self._summarize_bg(eid, uid, [
                    {"role": "user" if isinstance(m, HumanMessage) else "assistant",
                     "text": _content_to_text(m.content)[:_MAX_MSG_CHARS]}
                    for m in recent
                ])
            )
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
        except Exception:
            # 触发点自身失败（create_task）：释放标志，绝不抛
            self._store.release(eid, uid)
            logger.warning("[user-prefs] trigger failed eid=%s uid=%s",
                           eid, uid, exc_info=True)
            return None

        # 裁剪：同一次 state 更新内完成（checkpoint 安全）
        keep = _clamp(settings.user_prefs_keep_recent_messages, 4, 500)
        cutoff, preserved = self._compute_trim(list(messages), keep)
        # 水位重对齐到保留后缀的 user 消息数（防裁剪导致计数漂移）——与
        # user_count 同口径排除系统回写消息
        updates: Dict[str, Any] = {
            "pref_last_summarized_count": sum(
                1 for m in preserved
                if isinstance(m, HumanMessage)
                and not (m.additional_kwargs or {}).get(PREF_EXCLUDE_FLAG)
            ),
        }
        if cutoff > 0:
            updates["messages"] = [RemoveMessage(id=REMOVE_ALL_MESSAGES), *preserved]
        return updates

    # ============ 后台总结（fire-and-forget，永不抛）============

    async def _summarize_bg(
        self,
        enterprise_id: int,
        user_id: int,
        msgs: List[Dict[str, str]],
    ) -> None:
        try:
            from app.core.config import settings

            if not msgs:
                return
            # old_md 读取在 bg 内（触发路径零 IO await 的对应代价移到这里）
            old_md = await self._store.aload(enterprise_id, user_id)
            llm = self._get_llm_fn() if self._get_llm_fn is not None else self._default_llm()
            transcript = "\n".join(
                f"[{'用户' if m['role'] == 'user' else '助手'}] {m['text']}" for m in msgs
            )
            payload = (
                f"【现有偏好档案】\n{old_md.strip() or '（无）'}\n\n"
                f"【最近对话增量】\n{transcript}"
            )
            async with no_usage_metering():
                # 全局限并发：多用户同时触发时排队，防总结风暴挤占 provider
                # 配额影响其他用户主 agent 延迟（只在 bg 内等待，主路径无感）
                async with self._semaphore:
                    resp = await asyncio.wait_for(
                        llm.ainvoke(
                            [
                                SystemMessage(content=_SUMMARIZE_PROMPT),
                                HumanMessage(content=payload),
                            ],
                            # ★ 显式空 callbacks：ensure_config 在无 config 时会从
                            # contextvar 继承主 run 的 SSE handler 与 metadata
                            # （langchain_core/runnables/config.py L271），bg task 拷贝
                            # 上下文后若不覆盖，总结 token 事件会流入 astream_events
                            # → 前端 SSE 显示总结内容。传入空 callbacks 从源头阻断。
                            config={"callbacks": []},
                        ),
                        timeout=settings.user_prefs_llm_timeout_sec,
                    )
            content = _content_to_text(resp.content).strip()
            if content:
                await self._store.asave(enterprise_id, user_id, content[:_MAX_PREFS_CHARS])
                logger.info(
                    "[user-prefs] profile updated eid=%s uid=%s chars=%d",
                    enterprise_id, user_id, min(len(content), _MAX_PREFS_CHARS),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            # LLM 失败/超时/写盘失败：md 保持旧版，该轮偏好信号丢失可接受
            # （下次增量再学），绝不影响主聊天路径
            logger.warning(
                "[user-prefs] summarize failed eid=%s uid=%s",
                enterprise_id, user_id, exc_info=True,
            )
        finally:
            self._store.release(enterprise_id, user_id)

    @staticmethod
    def _default_llm():
        from app.agent.llm import get_llm_no_thinking

        return get_llm_no_thinking()
