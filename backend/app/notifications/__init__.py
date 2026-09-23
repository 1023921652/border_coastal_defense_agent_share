"""消息系统子包：通知的广播、查询、SSE 实时推送、TTL GC。

设计目标（工业级）：
- DB 为源、推送为辅：所有消息先落 MySQL，Redis pubsub 仅扇出实时通道
- fire-and-forget：广播失败仅 WARN + metric，不阻塞主业务（mineru ingest 等）
- 多租户隔离：所有 DAO 强制 (enterprise_id, user_id) WHERE，跨用户访问返 None
- 状态机驱动：notification.status ∈ {unread, read, archived} 显式转换
- 审计可追溯：created_at / pushed_at / read_at / archived_at 全生命周期时间戳
- 软删除优先：GC 先 status=archived（30d 可恢复），再物理 DELETE

子模块组织（业务模块 + API 路由分层，参照 app/auth/ + app/api/v1/auth.py）：
- models.py        Notification ORM（单表）
- schemas.py       Pydantic DTO（NotificationCreate / NotificationOut / NotificationListResponse）
- exceptions.py    业务异常基类（NotificationError）
- repository.py    async SQL DAO（接收 eid + uid）
- service.py       业务编排（abroadcast 含 DB + Redis 双写、agc_archive 双阶段 GC）
- migrations/      一次性 DB schema 迁移脚本（expand_categories）

FastAPI 路由层在 app/api/v1/notifications.py（REST + SSE 流式端点），
本子包不含 HTTP 代码，仅暴露 service / repository / schemas / exceptions 供路由 import。
"""
from app.notifications.exceptions import (
    NotificationError,
    NotificationForbidden,
    NotificationNotFound,
    NotificationValidationError,
)

__all__ = [
    "NotificationError",
    "NotificationNotFound",
    "NotificationForbidden",
    "NotificationValidationError",
]
