"""增量航迹发布端点（指控平台 BorderCoastalDefense → backend）。

数据流：POST /api/v3/tracks/publish → Redis pubsub（tracks:incremental）
→ lifespan subscriber（app/agent/tracks/subscriber.py）入队 TrackWindowRegistry。
发布端只 publish 不直接写 Registry：单一消费入口，多 worker 部署语义一致。
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, HTTPException

from app.agent.tracks.schemas import TrackPoint
from app.auth.deps import CurrentUser
from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v3/tracks", tags=["tracks"])

# 单批上限：1Hz 节奏下正常每秒 ≤50 目标；超限视为异常批（防内存/带宽滥用）
MAX_POINTS_PER_BATCH = 200


@router.post("/publish")
async def publish_tracks(points: list[TrackPoint], ctx: CurrentUser) -> dict:
    """指控平台每秒推送多目标增量航迹（JSON 数组）。"""
    if not points:
        return {"accepted": 0, "subscribers": 0}
    if len(points) > MAX_POINTS_PER_BATCH:
        raise HTTPException(
            status_code=413,
            detail=f"单批航迹点超上限 {MAX_POINTS_PER_BATCH}（当前 {len(points)}）",
        )
    # p.model_dump()：把 Pydantic 模型对象 转成 Python 字典。
    # json.dumps(...)：把 Python 对象（如 dict、list、str、int）转成 JSON 字符串。
    payload = json.dumps([p.model_dump() for p in points], ensure_ascii=False)
    # n_sub：Redis 返回的结果，表示有多少订阅者订阅这个频道。
    n_sub = await str_redis_client.publish(settings.tracks_channel, payload)
    return {"accepted": len(points), "subscribers": n_sub}
