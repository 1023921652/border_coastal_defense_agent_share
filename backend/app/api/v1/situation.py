"""大屏研判卡片 WS 端点（/api/v3/situation/stream）。

订阅 Redis situation:cards 频道，把装配智能体推送的研判卡片原样转发给
所有大屏连接（P0/P1/P2 三通道由前端按 priority 渲染）。

与 voice WS 的差异（刻意的）：
- **不做单会话互斥**：大屏允许多端同时在线（指挥席 + 参谋席），只做
  进程级 Semaphore 总并发上限
- **无业务状态机**：单一 pubsub 源顺序消费，无需 queue+sender 串行化层
  （notifications SSE 同款直循环）
- receive 只做断开探测：客户端任何上行消息（含 ping）读取后丢弃

下行协议（JSON 文本帧）：
- {"type": "hello"}            建连确认（前端据此标记通道可用）
- {"type": "card", "data": …}  研判卡片（契约见 maritime/assembly.py）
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

_CLOSE_AUTH_FAILED = 4401
_CLOSE_QUOTA = 4429

_HEARTBEAT_SEC = 15.0
_GET_MESSAGE_TIMEOUT_SEC = 2.0


async def _recv_probe(websocket: WebSocket) -> None:
    """断开探测：消费并丢弃上行；客户端断开时本 task 正常结束。

    必须并行于 pubsub 循环跑——否则 pubsub 静默期（30s 心跳间隔）内无人
    调 receive，僵尸连接会一直占 Semaphore。
    """
    try:
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception:  # noqa: BLE001 探测任务吞掉一切，主循环查 done() 退出
        pass


@router.websocket("/api/v3/situation/stream")
async def situation_stream_ws(
    websocket: WebSocket,
    ctx: AuthContext = Depends(get_ws_ctx),
) -> None:
    if SITUATION_WS_SEMAPHORE.locked():
        raise WebSocketException(code=_CLOSE_QUOTA, reason="situation ws connections full")

    async with SITUATION_WS_SEMAPHORE:
        await websocket.accept()
        recv_task = asyncio.create_task(_recv_probe(websocket), name="situation-ws-recv")
        pubsub = str_redis_client.pubsub()
        try:
            await pubsub.subscribe(settings.situation_channel)
            await websocket.send_text(json.dumps({"type": "hello"}))
            logger.info(
                "[situation-ws] connected eid=%s uid=%s", ctx.tenant_id, ctx.user_id
            )

            last_heartbeat = asyncio.get_event_loop().time()
            while True:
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
                        card = json.loads(payload)
                    except (json.JSONDecodeError, TypeError):
                        logger.warning(
                            "[situation-ws] 坏卡片丢弃：%r", str(payload)[:200]
                        )
                        continue
                    await websocket.send_text(json.dumps(
                        {"type": "card", "data": card}, ensure_ascii=False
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
