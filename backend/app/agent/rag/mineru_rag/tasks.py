"""Redis 异步任务状态机（v9）。

任务生命周期：pending → parsing → ingesting → ready | failed
TTL = settings.mineru_task_ttl_sec（默认 1 天）。

key 设计：
- `mineru:task:{task_id}` → hash(state, document_id, progress, error, created_at, updated_at)
- `mineru:dedup:{enterprise_id}:{content_sha256}` → document_id（幂等键，30 天 TTL，per-enterprise 隔离）
- `mineru:meta_pending` → set of "{eid}:{did}"，fire-and-forget 写失败时的补偿队列
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from app.core.config import settings
from app.core.time import now_bj_aware
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

_TASK_PREFIX = "mineru:task:"
_DEDUP_PREFIX = "mineru:dedup:"
_DEDUP_TTL_SEC = 30 * 86400  # 30 天
_META_PENDING_KEY = "mineru:meta_pending"

VALID_STATES = ("pending", "parsing", "ingesting", "ready", "failed")


def _now_bj_iso() -> str:
    """北京墙上时间 aware ISO（'+08:00' 后缀），与 auth/schemas.BjDatetime 同形态。"""
    return now_bj_aware().isoformat()


def new_task_id() -> str:
    return uuid.uuid4().hex


async def create_task(*, content_sha256: str | None = None) -> str:
    """创建 pending 任务；返回 task_id。

    若传了 content_sha256，会同时写 dedup key 指向空值占位（后续 set_ready 再回填 doc_id）。
    """
    task_id = new_task_id()
    now = _now_bj_iso()
    payload: dict[str, Any] = {
        "state": "pending",
        "progress": 0,
        "created_at": now,
        "updated_at": now,
    }
    if content_sha256:
        payload["content_sha256"] = content_sha256
    await str_redis_client.set(
        f"{_TASK_PREFIX}{task_id}",
        json.dumps(payload),
        ex=settings.mineru_task_ttl_sec,
    )
    return task_id


async def set_state(
    task_id: str,
    state: str,
    *,
    document_id: int | None = None,
    progress: int | None = None,
    error: str | None = None,
    already_ingested: bool | None = None,
    existing_category_id: int | None = None,
) -> None:
    """更新任务状态。state 必须在 VALID_STATES 内。

    可选字段 already_ingested / existing_category_id：dedup 命中时由
    _run_ingest_task 透传给前端展示提示。
    """
    if state not in VALID_STATES:
        raise ValueError(f"invalid task state: {state!r}")
    raw = await str_redis_client.get(f"{_TASK_PREFIX}{task_id}")
    if not raw:
        logger.warning("set_state: task not found (expired?): %s", task_id)
        return
    try:
        payload = json.loads(raw)
    except Exception:
        logger.exception("set_state: corrupted payload, resetting: %s", task_id)
        payload = {}
    payload["state"] = state
    payload["updated_at"] = _now_bj_iso()
    if document_id is not None:
        payload["document_id"] = document_id
    if progress is not None:
        payload["progress"] = max(0, min(100, int(progress)))
    if error is not None:
        payload["error"] = str(error)[:2000]
    if already_ingested is not None:
        payload["already_ingested"] = bool(already_ingested)
    if existing_category_id is not None:
        payload["existing_category_id"] = int(existing_category_id)
    await str_redis_client.set(
        f"{_TASK_PREFIX}{task_id}",
        json.dumps(payload),
        ex=settings.mineru_task_ttl_sec,
    )


async def get_task(task_id: str) -> dict[str, Any] | None:
    raw = await str_redis_client.get(f"{_TASK_PREFIX}{task_id}")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        logger.exception("get_task: corrupted payload: %s", task_id)
        return {"state": "failed", "error": "corrupted task payload"}


# ==========================================
# 幂等 dedup key（per-enterprise：content_sha256 → document_id）
# ==========================================
async def get_dedup_document_id(*, enterprise_id: int, content_sha256: str) -> int | None:
    """命中返回 document_id，未命中返回 None。

    per-enterprise 隔离：不同企业上传同 sha 互不干扰。
    兼容：若 per-eid key 未命中，会回退查旧全局 key（dedup 命中时自动迁移到 per-eid）。
    回退兼容代码可在 fix_category_drift 迁移脚本统一清理后移除。
    """
    eid = int(enterprise_id)
    v = await str_redis_client.get(f"{_DEDUP_PREFIX}{eid}:{content_sha256}")
    if v:
        try:
            return int(v)
        except Exception:
            logger.exception("get_dedup_document_id: corrupted value: %r", v)
            return None
    # 回退查旧全局 key（dedup key 命中时自动续期到 per-eid 命名空间）
    v_old = await str_redis_client.get(f"{_DEDUP_PREFIX}{content_sha256}")
    if not v_old:
        return None
    try:
        doc_id = int(v_old)
    except Exception:
        logger.exception("get_dedup_document_id (legacy): corrupted value: %r", v_old)
        return None
    # 自动迁移到 per-eid key
    await str_redis_client.set(
        f"{_DEDUP_PREFIX}{eid}:{content_sha256}",
        str(doc_id),
        ex=_DEDUP_TTL_SEC,
    )
    return doc_id


async def set_dedup_document_id(*, enterprise_id: int, content_sha256: str, document_id: int) -> None:
    """写入 per-enterprise dedup key。"""
    eid = int(enterprise_id)
    await str_redis_client.set(
        f"{_DEDUP_PREFIX}{eid}:{content_sha256}",
        str(document_id),
        ex=_DEDUP_TTL_SEC,
    )


# ==========================================
# meta 补偿队列（fire-and-forget 失败时持久化到 Redis）
# ==========================================
async def mark_meta_pending(*, enterprise_id: int, document_id: int, payload: dict) -> None:
    """记录失败任务到 Redis list；lifespan 启动期对账消费。

    payload 是 _apersist_document_meta 的关键字参数序列化字典，reconciler 反序列化
    后直接调 _apersist_document_meta 重试。
    """
    eid = int(enterprise_id)
    did = int(document_id)
    entry = {"eid": eid, "did": did, "payload": payload}
    try:
        await str_redis_client.rpush(_META_PENDING_KEY, json.dumps(entry, ensure_ascii=False))
    except Exception:
        logger.exception(
            "mark_meta_pending redis rpush failed (non-fatal): eid=%d did=%d", eid, did,
        )


async def pop_meta_pending_batch(limit: int = 1000) -> list[dict]:
    """启动期消费：从 list 弹出至多 limit 个 entry（含 eid/did/payload）。

    用 lpop 而非 lrange：lpop 是原子弹出，多 worker 同时启动不会重复处理。
    """
    if limit <= 0:
        return []
    out: list[dict] = []
    for _ in range(limit):
        raw = await str_redis_client.lpop(_META_PENDING_KEY)
        if not raw:
            break
        try:
            entry = json.loads(raw)
            if isinstance(entry, dict) and "eid" in entry and "payload" in entry:
                out.append(entry)
            else:
                logger.warning("pop_meta_pending_batch: malformed entry: %r", raw)
        except (ValueError, TypeError):
            logger.warning("pop_meta_pending_batch: corrupted entry: %r", raw)
            continue
    return out
