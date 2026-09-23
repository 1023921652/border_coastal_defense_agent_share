"""偏好注入中间件：把 per-user 偏好档案拼进 SystemMessage。

对齐 deepagents MemoryMiddleware 的「档案注入 system prompt」行为语义，
但 per-user 动态路径（单例 agent 服务多租户，sources 无法静态表达）。

幂等关键：**整体替换** system_message 而非追加——thread_id = user_id 单线程
多轮 + tool loop 内多次 model call，追加会逐轮膨胀；每次调用都从 base_prompt
重建，天然幂等。读走 TTL 缓存 + asave 主动失效 → 总结完成后同会话下一次
model call 即拿到新档案。

铁律：任何失败只 WARN 降级为原 system_message，绝不阻塞聊天主链路。
"""
from __future__ import annotations

import logging
from typing import Callable, Tuple, Optional

from langchain.agents.factory import ModelRequest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage

from app.agent.user_preferences.store import PreferenceStore

logger = logging.getLogger("user_preferences")

# 档案注入段的固定标题（区别于 base_prompt 正文）
_INJECTION_HEADER = "\n\n## 用户偏好（长期记忆，持续精炼）\n\n"


def _resolve_identity(state: dict) -> Optional[Tuple[int, int]]:
    """身份解析：contextvar 主（asyncio task 内自动透传），state 兜底。

    返回 (enterprise_id, user_id)；任一缺失返 None（task 请求路径本就无身份，
    直接放行不注入）。
    """
    from app.core.tenant import get_current_tenant_id, get_current_user_id

    eid = get_current_tenant_id()
    uid = get_current_user_id()
    if eid is None or uid is None:
        eid = state.get("tenant_id")
        uid = state.get("user_id")
    if isinstance(eid, int) and isinstance(uid, int) and eid > 0 and uid > 0:
        return eid, uid
    return None


def _build_system_message(base_prompt: str, prefs: str) -> SystemMessage:
    return SystemMessage(content=base_prompt + _INJECTION_HEADER + prefs.strip())


class PreferenceInjectionMiddleware(AgentMiddleware):
    """每次 model call 把用户偏好档案注入 SystemMessage（幂等整体替换）。"""

    def __init__(self, store: PreferenceStore, base_prompt: str) -> None:
        super().__init__()
        self._store = store
        self._base_prompt = base_prompt

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], object],
    ) -> object:
        identity = _resolve_identity(request.state)
        if identity is not None and request.system_message is not None:
            eid, uid = identity
            try:
                prefs = self._store.load_sync(eid, uid)
                if prefs.strip():
                    request.system_message = _build_system_message(
                        self._base_prompt, prefs
                    )
            except Exception:
                logger.warning(
                    "[user-prefs] inject failed eid=%s uid=%s (fallback to base)",
                    eid, uid, exc_info=True,
                )
        return handler(request)

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], object],
    ) -> object:
        identity = _resolve_identity(request.state)
        if identity is not None and request.system_message is not None:
            eid, uid = identity
            try:
                prefs = await self._store.aload(eid, uid)
                if prefs.strip():
                    request.system_message = _build_system_message(
                        self._base_prompt, prefs
                    )
            except Exception:
                logger.warning(
                    "[user-prefs] inject failed eid=%s uid=%s (fallback to base)",
                    eid, uid, exc_info=True,
                )
        return await handler(request)
