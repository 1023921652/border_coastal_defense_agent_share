"""graph_rag 战术知识图谱业务异常（子包内部 + routes 层 HTTP 翻译）。

设计参照 app/notifications/exceptions.py：每个业务子包自定义异常基类，
不依赖跨包 DomainException（项目无此约定）。routes 层用统一 _to_http()
翻译，端点内不散落 try/except 分支。
"""
from __future__ import annotations


class GraphRagError(Exception):
    """graph_rag 子包业务异常基类。"""

    def __init__(self, message: str = "", *, cause: Exception | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.cause = cause


class GraphUnavailableError(GraphRagError):
    """NebulaGraph 不可达 / 认证失败 / 会话获取失败（→ HTTP 503）。"""


class GraphQueryError(GraphRagError):
    """nGQL 执行失败（→ HTTP 500，附服务端 error_msg 便于排障）。"""


class GraphSchemaNotReadyError(GraphRagError):
    """图空间 schema 未初始化或心跳等待超时（→ HTTP 409，提示先 ensure-schema）。"""


class GraphTargetNotFoundError(GraphRagError):
    """目标不存在 / 跨租户访问（业务上等同不存在，404 不泄露存在性）。"""


class GraphVertexExistsError(GraphRagError):
    """写入的 vid 已存在（→ HTTP 409）。"""
