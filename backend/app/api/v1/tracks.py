"""增量航迹发布端点（指控平台仿真（app/simulation 剧本）→ backend）。

数据流：POST /api/v1/agent/tracks → Redis pubsub（tracks:incremental）
→ lifespan subscriber（app/agent/tracks/subscriber.py）入队 TrackWindowRegistry。
发布端只 publish 不直接写 Registry：单一消费入口，多 worker 部署语义一致。

请求体是 UpstreamEventStream 整包对象（batchTimestamp + targets 数组），
payload 原样整包 JSON 透传（响应为统一信封，见 app/api/envelope.py；
超限 413 → 信封业务码 41301）。
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, HTTPException

from app.agent.tracks.schemas import UpstreamEventStream
from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

# 响应统一信封由 app/api/envelope.py 的 EnvelopeMiddleware 按前缀包装（非 route_class）
router = APIRouter(prefix="/api/v1/agent/tracks", tags=["tracks"])

# 单批上限 200（接口文档 V1.0 6.1.8：超限 413 → 信封业务码 41301）
MAX_TARGETS_PER_BATCH = 200


@router.post("")
async def publish_tracks(stream: UpstreamEventStream) -> dict:
    """指控平台每秒推送多目标增量航迹事件流（UpstreamEventStream 整包）。"""
    if not stream.targets:
        return {"accepted": 0, "subscribers": 0}
    if len(stream.targets) > MAX_TARGETS_PER_BATCH:
        raise HTTPException(
            status_code=413,
            detail=f"单批航迹目标超上限 {MAX_TARGETS_PER_BATCH}（当前 {len(stream.targets)}）",
        )
    # model_dump()：Pydantic 模型 → Python dict；整包原样透传给订阅方
    payload = json.dumps(stream.model_dump(), ensure_ascii=False)
    # n_sub：Redis 返回的结果，表示有多少订阅者订阅这个频道。
    n_sub = await str_redis_client.publish(settings.tracks_channel, payload)
    return {"accepted": len(stream.targets), "subscribers": n_sub}
