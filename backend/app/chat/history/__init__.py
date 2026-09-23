"""聊天历史子包：可检索、可导出、文件系统持久化 + jieba 全文搜索。

子模块组织（参照 app/agent/rag/mineru_rag/ 同款职责分层）：
- models.py        ChatMessage + ChatMessageKeyword ORM
- schemas.py       API DTO
- exceptions.py    业务异常基类
- config.py        子模块 settings
- tokenizer.py     jieba 封装
- repository.py    async SQL DAO
- file_store.py    文件 IO + 熔断器
- service.py       业务编排
- routes.py        FastAPI 路由（被 app/api/v1/chat.py include）
- legacy.py        旧 app/chat/history.py helper 兼容层
"""
from app.chat.history.exceptions import (
    CircuitOpenError,
    HistoryError,
    NotFoundError,
    PersistenceError,
    ValidationError,
)
from app.chat.history.legacy import (  # noqa: F401 — 兼容旧调用点
    _extract_keywords,
    _merge_keywords,
    _upsert_session_index,
    messages_to_dict,
    messages_to_markdown,
)

__all__ = [
    "HistoryError",
    "NotFoundError",
    "PersistenceError",
    "CircuitOpenError",
    "ValidationError",
    # 兼容旧 API（仅供现有调用点继续工作；新代码用 service/repository）
    "_upsert_session_index",
    "_extract_keywords",
    "_merge_keywords",
    "messages_to_markdown",
    "messages_to_dict",
]
