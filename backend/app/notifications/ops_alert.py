"""运维通知（ops category）：基础设施异常 + 后端 500 推送消息中心。

设计要点：
- **被动捕获**：仅在操作失败点埋点调用，不做主动探活
- **永不抛**：两个公开入口全路径吞异常——通知链路自身的任何失败
  （含 abroadcast / 身份解析）绝不影响业务主流程，兜底 logger.critical
- **进程内存冷却**（禁用 Redis——它本身可能是故障对象）：同一冷却 key
  在 ``notif_ops_cooldown_sec`` 窗口内只发首条，后续抑制并在下一条
  body 里聚合计数（「本窗口累计 N 次」）。组件健康是进程级事实，
  key 不含 eid（多用户共享窗口，防风暴最强）；多 pod 各自冷却可接受
- **fire-and-forget**：abroadcast 经 create_task 后台执行（其内部已吞
  DB / Redis 失败），task 集防 GC（照抄 chat/service.py 先例）
- **身份解析两级**：基础设施埋点走 contextvar（with_tenant_context 内
  或 create_task 拷贝均可取）；500 handler 里 contextvar 不可见
  （finally 先 reset + BaseHTTPMiddleware 子 task 不回传），改从
  Authorization header 解析（build_auth_context_from_token，注意其内部
  含 Redis 查询——调用方不得在响应关键路径 await）
- **双缺失降级**：无用户上下文（lifespan / 后台任务 / 未登录请求）仅
  logger.critical 留痕，不广播

category='ops' 前端语义：消息中心「运维」tab 专查；用户消息三 tab
（全部 / 未读 / 严重）与 toast / 铃铛角标 / 登录 catch-up 均排除。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Literal, Optional

from app.notifications.schemas import NotificationCreate

logger = logging.getLogger(__name__)

OpsComponent = Literal["mysql", "milvus", "mineru", "redis", "server", "operator"]

_SEVERITY: dict[str, str] = {
    "mysql": "critical",
    "milvus": "error",
    "mineru": "error",
    "redis": "warning",
    "server": "error",
}
_LABEL: dict[str, str] = {
    "mysql": "MySQL 数据库",
    "milvus": "Milvus 向量库",
    "mineru": "MinerU 解析服务",
    "redis": "Redis 缓存",
    "server": "后端服务",
}
_ERR_SNIPPET_MAX = 300

# 冷却状态：key -> [last_sent_monotonic, suppressed_count]
_cooldown_state: dict[str, list] = {}
# 防 GC task 集（fire-and-forget 广播）
_alert_tasks: set[asyncio.Task] = set()
# 时间间接层：测试 patch 点（mock _now 推进冷却窗口）
_now = time.monotonic


def _check_cooldown(key: str) -> tuple[bool, int]:
    """冷却判定。返回 (允许发送, 本窗口累计次数含本次)。

    - 首次（无记录）→ (True, 1) 并记录时间戳
    - 窗口内 → (False, suppressed+1)
    - 窗口过期 → (True, suppressed+1)：携带上一窗口被抑制的次数进新通知
      的 body（「本窗口累计 N 次」体现实际总量），随后重置计数
    """
    from app.core.config import settings

    window = max(1, int(settings.notif_ops_cooldown_sec))
    state = _cooldown_state.get(key)
    now = _now()
    if state is None:
        _cooldown_state[key] = [now, 0]
        return True, 1
    last_sent, suppressed = state
    if now - last_sent < window:
        state[1] = suppressed + 1
        return False, suppressed + 1
    # 窗口过期：上一窗口累计（suppressed + 本次）写进新通知 body，再重置
    _cooldown_state[key] = [now, 0]
    return True, suppressed + 1


def _reset_cooldown_for_test() -> None:
    """测试专用：清空冷却状态。"""
    _cooldown_state.clear()


def _track_alert_task(task: asyncio.Task) -> None:
    """注册到全局集合防 GC；完成自动移除。"""
    _alert_tasks.add(task)
    task.add_done_callback(_alert_tasks.discard)


async def _do_broadcast(*, eid: int, uid: int, payload: NotificationCreate) -> None:
    """后台广播（永不抛）：abroadcast 内部已吞 DB / Redis 失败，此处兜底 catastrophic 路径。"""
    try:
        from app.notifications.service import abroadcast

        await abroadcast(eid=eid, uid=uid, payload=payload)
    except Exception as e:  # noqa: BLE001 —— 通知链路兜底，绝不向上传播
        logger.critical("[ops_alert] broadcast failed (eid=%s uid=%s code=%s): %s",
                        eid, uid, payload.code, e)


async def areport_service_error(
    component: OpsComponent,
    operation: str,
    error: BaseException,
    *,
    eid: Optional[int] = None,
    uid: Optional[int] = None,
) -> bool:
    """基础设施异常上报（mysql / milvus / mineru / redis）。**永不抛**。

    - 冷却：同 component 窗口内只发首条，后续抑制（返 False）
    - 身份：显式参数优先 → contextvar fallback；双缺失仅 logger.critical
    - 通知 category='ops'，code=ops.infra.{component}.unavailable

    返回 True = 已派发广播 task（不代表落库成功）。
    """
    try:
        allowed, count = _check_cooldown(str(component))
        if not allowed:
            return False

        if eid is None:
            from app.core.tenant import get_current_tenant_id
            eid = get_current_tenant_id()
        if uid is None:
            from app.core.tenant import get_current_user_id
            uid = get_current_user_id()
        if not eid or not uid or eid <= 0 or uid <= 0:
            logger.critical(
                "[ops_alert] %s 故障但无用户上下文，仅日志留痕："
                "operation=%s error=%s: %s",
                _LABEL.get(component, component), operation,
                type(error).__name__, str(error)[:_ERR_SNIPPET_MAX],
            )
            return False

        err_snippet = str(error)[:_ERR_SNIPPET_MAX]
        payload = NotificationCreate(
            category="ops",
            severity=_SEVERITY[component],
            code=f"ops.infra.{component}.unavailable",
            title=f"{_LABEL[component]}服务异常",
            body=f"操作 {operation} 失败：{err_snippet}（本窗口累计 {count} 次）",
            payload={
                "component": component,
                "operation": operation,
                "error_type": type(error).__name__,
            },
        )
        task = asyncio.create_task(_do_broadcast(eid=eid, uid=uid, payload=payload))
        _track_alert_task(task)
        return True
    except Exception as e:  # noqa: BLE001 —— 上报入口兜底，绝不影响业务
        logger.critical("[ops_alert] areport_service_error 自身失败: %s", e)
        return False


async def areport_unhandled_exception(
    auth_header: str,
    method: str,
    path: str,
    error: BaseException,
) -> bool:
    """后端未捕获异常（500）上报。**永不抛**。

    供全局异常处理器（core/errors.py）调用——该处 contextvar 已不可见，
    身份从 Authorization Bearer token 解析（build_auth_context_from_token
    完整校验链，失败抛 HTTPException）。**内部含 Redis 查询（jti / user
    黑名单），调用方必须 create_task 后台执行，不得阻塞 500 响应。**

    - 冷却 key = ``server:{异常类型名}``（按类型独立窗口：防风暴同时
      保留不同 bug 的可见性）
    - 无 / 失效 token → 仅 logger.critical（未登录请求的 500 无接收人）
    """
    try:
        key = f"server:{type(error).__name__}"
        allowed, count = _check_cooldown(key)
        if not allowed:
            return False

        token = ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        if not token:
            logger.critical(
                "[ops_alert] 500 无 Authorization，仅日志留痕：%s %s 抛出 %s: %s",
                method, path, type(error).__name__, str(error)[:_ERR_SNIPPET_MAX],
            )
            return False

        from app.auth.deps import build_auth_context_from_token
        try:
            auth_ctx = await build_auth_context_from_token(token)
        except Exception as e:  # noqa: BLE001 —— HTTPException(401) 等校验失败
            logger.critical(
                "[ops_alert] 500 身份解析失败，仅日志留痕：%s %s 抛出 %s（token 校验: %s）",
                method, path, type(error).__name__, e,
            )
            return False

        err_snippet = str(error)[:_ERR_SNIPPET_MAX]
        payload = NotificationCreate(
            category="ops",
            severity=_SEVERITY["server"],
            code="ops.server.unhandled",
            title=f"{_LABEL['server']}异常",
            body=f"{method} {path} 抛出 {type(error).__name__}: {err_snippet}"
                 f"（本窗口累计 {count} 次）",
            payload={
                "method": method,
                "path": path,
                "error_type": type(error).__name__,
            },
        )
        task = asyncio.create_task(
            _do_broadcast(eid=auth_ctx.tenant_id, uid=auth_ctx.user_id, payload=payload),
        )
        _track_alert_task(task)
        return True
    except Exception as e:  # noqa: BLE001 —— 上报入口兜底，绝不影响业务
        logger.critical("[ops_alert] areport_unhandled_exception 自身失败: %s", e)
        return False


def fire_unhandled_alert(auth_header: str, method: str, path: str, error: BaseException) -> None:
    """同步派发 500 运维通知（供全局异常 handler 调用，**永不抛**）。

    create_task 后台执行 areport_unhandled_exception——身份解析
    （build_auth_context_from_token）含 Redis 查询，绝不在响应关键路径
    await。handler 侧直接调用即可，无需额外 try/except。
    """
    try:
        task = asyncio.create_task(
            areport_unhandled_exception(auth_header, method, path, error),
        )
        _track_alert_task(task)
    except Exception as e:  # noqa: BLE001 —— 极端：无运行中 event loop 等
        logger.critical("[ops_alert] fire_unhandled_alert 派发失败: %s", e)
