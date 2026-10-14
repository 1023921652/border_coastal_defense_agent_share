"""大屏研判卡片 WS 端点（/api/v3/situation/stream）。

订阅 Redis situation:cards 频道，把装配智能体推送的研判卡片转发给所有
大屏连接（P0/P1/P2 三通道由前端按 priority 渲染）；接收上行 coa_request
激活方案生成智能体（双入口之一，另一入口为主控 route_to_coa）。

与 voice WS 的差异（刻意的）：
- **不做单会话互斥**：大屏允许多端同时在线（指挥席 + 参谋席），只做
  进程级 Semaphore 总并发上限
- **无业务状态机**：单一 pubsub 源顺序消费，无需 queue+sender 串行化层
  （notifications SSE 同款直循环）
- receive 兼断开探测与业务上行：coa_request 业务化处理，其余消息丢弃

上行协议（JSON 文本帧）：
- {"type": "coa_request", "situation_id": "…", "suggestion": "…", "constraints": "…"}
  P0 卡片「处置方案」按钮确认下发；suggestion 为值班员人工填入的处置指令、
  constraints 为人工处置约束（均可选留空——建议空则按态势数据直接生成；
  非 str 丢弃置空，suggestion 超 500 字 / constraints 超 300 字防御性截断）

下行协议（JSON 文本帧）：
- {"type": "hello"}            建连确认（前端据此标记通道可用）
- {"type": "card", "data": …}  研判卡片（契约见 maritime/assembly.py）
- {"type": "coa_ack", "situation_id": …}        方案请求受理确认
- {"type": "coa_result", "situation_id": …, "md": …, "card": {…}}
                               方案卡（含关联态势卡摘要；error 帧为
                               {"type":"coa_result","situation_id":…,"error":"…"}）
- {"type": "ping"}             15s 服务端心跳（防反代 idle 断连）

关闭码：4401 认证失败 / 4429 并发上限。
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, WebSocketException

from app.api.v1.voice import get_ws_ctx
from app.auth.deps import AuthContext
from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

router = APIRouter(tags=["situation"])

# 进程级并发闸（多 pod 场景各 pod 各自上限，不做跨 pod 精确计数）
SITUATION_WS_SEMAPHORE = asyncio.Semaphore(settings.situation_ws_max_connections)

# fire-and-forget 方案生成任务集（防 GC；结果经 pubsub coa_result 帧回流量）
_COA_TASKS: set[asyncio.Task] = set()

_CLOSE_AUTH_FAILED = 4401
_CLOSE_QUOTA = 4429

_HEARTBEAT_SEC = 15.0
_GET_MESSAGE_TIMEOUT_SEC = 2.0
# 值班员处置指令/约束上限（与前端 textarea maxlength 对齐；服务端兜底防滥用）
_SUGGESTION_MAX_CHARS = 500
_CONSTRAINTS_MAX_CHARS = 300


def _on_coa_task_done(task: asyncio.Task) -> None:
    _COA_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-ws] coa task crashed", exc_info=task.exception())


async def _recv_loop(websocket: WebSocket, ctx: AuthContext) -> None:
    """上行消费：断开探测（读上行，断开时本 task 正常结束）+ coa_request 业务化。

    必须并行于 pubsub 循环跑——否则 pubsub 静默期（30s 心跳间隔）内无人
    调 receive，僵尸连接会一直占 Semaphore。
    """
    while True:
        try:
            raw = await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            return  # 客户端断开，主循环查 done() 退出
        except Exception:  # noqa: BLE001 探测任务吞掉一切
            return

        # 业务帧尽力解析；解析失败当心跳丢弃（保持探测职责不变）
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if not (isinstance(msg, dict) and msg.get("type") == "coa_request"):
            continue
        sid = msg.get("situation_id")
        if not isinstance(sid, str) or not sid.strip():
            continue

        sid = sid.strip()
        # 值班员人工指令/约束：非 str 丢弃置空；不信任客户端 maxlength，防御性截断
        suggestion = msg.get("suggestion")
        if not isinstance(suggestion, str):
            suggestion = ""
        suggestion = suggestion.strip()[:_SUGGESTION_MAX_CHARS]
        constraints = msg.get("constraints")
        if not isinstance(constraints, str):
            constraints = ""
        constraints = constraints.strip()[:_CONSTRAINTS_MAX_CHARS]
        logger.info(
            "[situation-ws] coa_request sid=%s eid=%s uid=%s "
            "suggestion=%d字 constraints=%d字",
            sid, ctx.tenant_id, ctx.user_id, len(suggestion), len(constraints),
        )
        try:
            await websocket.send_text(
                json.dumps({"type": "coa_ack", "situation_id": sid})
            )
        except Exception:  # noqa: BLE001 客户端可能已断开，任务就此结束
            return

        # 延迟 import 断环：api 层 → service → agent → tools（tools 顶部无 api 依赖，
        # 但保持 api 模块头部轻加载的习惯，与 voice/notifications 装配一致）
        from app.agent.subagent.coa_agent.service import generate_and_dispatch

        task = asyncio.create_task(
            generate_and_dispatch(sid, suggestion, constraints), name=f"coa-{sid}"
        )
        _COA_TASKS.add(task)
        task.add_done_callback(_on_coa_task_done)


@router.websocket("/api/v3/situation/stream")
async def situation_stream_ws(
    websocket: WebSocket,
    ctx: AuthContext = Depends(get_ws_ctx),
) -> None:
    if SITUATION_WS_SEMAPHORE.locked():
        raise WebSocketException(code=_CLOSE_QUOTA, reason="situation ws connections full")

    async with SITUATION_WS_SEMAPHORE:
        await websocket.accept()
        #   服务器不会收到任何通知。断开这个事实，只有在你主动去「读」或「写」这个连接时，才会以异常的形式暴露出来。
        #
        #   - 去写（send_text）→ 抛异常，你知道它断了
        #   - 去读（receive_text）→ 抛 WebSocketDisconnect，你知道它断了
        #   - 既不读也不写 → 服务器永远蒙在鼓里，连接挂着，像没人接的电话
        recv_task = asyncio.create_task(
            _recv_loop(websocket, ctx), name="situation-ws-recv"
        )
        pubsub = str_redis_client.pubsub()
        try:
            await pubsub.subscribe(settings.situation_channel)
            await websocket.send_text(json.dumps({"type": "hello"}))
            logger.info(
                "[situation-ws] connected eid=%s uid=%s", ctx.tenant_id, ctx.user_id
            )

            last_heartbeat = asyncio.get_event_loop().time()
            while True:
                # 检测客户端是否断开连接
                if recv_task.done():
                    break
                try:
                    msg = await asyncio.wait_for(
                        pubsub.get_message(
                            ignore_subscribe_messages=True, timeout=1.0
                        ),
                        timeout=_GET_MESSAGE_TIMEOUT_SEC,
                    )
                except asyncio.TimeoutError:
                    msg = None

                if msg and msg.get("type") == "message":
                    payload = msg.get("data")
                    if isinstance(payload, bytes):
                        payload = payload.decode("utf-8", errors="replace")
                    try:
                        envelope = json.loads(payload)
                    except (json.JSONDecodeError, TypeError):
                        logger.warning(
                            "[situation-ws] 坏消息丢弃：%r", str(payload)[:200]
                        )
                        continue
                    if isinstance(envelope, dict) and envelope.get("type") == "coa_result":
                        # 方案帧已是完整 envelope（service 组装），原样透传
                        await websocket.send_text(
                            json.dumps(envelope, ensure_ascii=False)
                        )
                    else:
                        # 旧版 card 无 type 字段 → 包装下发（向后兼容）
                        await websocket.send_text(json.dumps(
                            {"type": "card", "data": envelope}, ensure_ascii=False
                        ))
                    continue

                now = asyncio.get_event_loop().time()
                if now - last_heartbeat >= _HEARTBEAT_SEC:
                    await websocket.send_text(json.dumps({"type": "ping"}))
                    last_heartbeat = now
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception:  # noqa: BLE001 后台推送通道，不冒泡
            logger.exception("[situation-ws] stream loop error")
        finally:
            recv_task.cancel()
            try:
                await pubsub.unsubscribe(settings.situation_channel)
                await pubsub.aclose()
            except Exception:  # noqa: BLE001
                logger.debug("[situation-ws] pubsub close error", exc_info=True)
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001 客户端可能已断开
                pass
            logger.info(
                "[situation-ws] disconnected eid=%s uid=%s",
                ctx.tenant_id, ctx.user_id,
            )
