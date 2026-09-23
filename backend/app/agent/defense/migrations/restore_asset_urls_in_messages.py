"""一次性数据修复：还原 chat_messages.raw_payload 中的 data URL → asset://。

背景：
- 历史问题：早期 stream_chat/nonstream_chat 在调 LLM 前会把 asset:// 替换为
  base64 data URL（LLM provider 不识别 asset:// 协议），但持久化时未还原，
  导致 chat_messages.raw_payload 里只剩 data URL，前端 list_messages 解不出
  image_asset_ids → 历史回放图片不显示。
- 修复后（chat/service.py 加 _restore_asset_urls_in_final_messages）：新发的
  图片消息 raw_payload 已含 asset://，但旧数据需此脚本一次性修复。

sha256 陷阱：
- chat_assets.sha256 是「上传时原始 bytes」的 sha256（assets_service:110）
- 实际存储的文件是「EXIF 剥离后的 clean_content」（assets_service:169）
- raw_payload 里 data URL 的 base64 解码后 = clean_content
- 所以 raw_payload.data_url → sha256 ≠ chat_assets.sha256（两者来源不同）

策略：
- 第 1 步：遍历所有 chat_assets，从 storage 读 bytes（= clean_content）
  → 算 clean_sha256 → 建 (eid, clean_sha256) → asset_id 映射
- 第 2 步：SELECT chat_messages WHERE raw_payload LIKE '%data:image%'
- 第 3 步：逐条解析 data URL → base64 decode → clean_sha256 → 查映射
  → UPDATE raw_payload 把 url 换成 asset://<id>

幂等：再跑一次也不会重复替换（asset:// 已无 data: 前缀）。
dry-run：默认仅打印统计，--apply 才真正 UPDATE。

用法：
    cd backend
    uv run python -m app.agent.defense.migrations.restore_asset_urls_in_messages            # dry-run
    uv run python -m app.agent.defense.migrations.restore_asset_urls_in_messages --apply    # 真正执行
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import logging
import re
import sys
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError

from app.chat.history.models import ChatAsset, ChatMessage
from app.chat.history.storage import build_asset_key, get_storage_backend
from app.db.mysql.session import async_session_factory, engine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("restore_asset_urls")

# data:image/...;base64,xxxxx
_DATA_URL_RE = re.compile(r"^data:([^;]+);base64,(.+)$", re.DOTALL)


async def _abuild_clean_sha_index() -> dict[tuple[int, str], str]:
    """遍历所有 chat_assets 行，从 storage 读 bytes → 算 sha256 → 建映射。

    key: (enterprise_id, clean_sha256)
    value: asset_id

    用于反向查找：raw_payload.data_url → sha256 → asset_id。
    """
    out: dict[tuple[int, str], str] = {}
    backend = get_storage_backend()
    async with async_session_factory() as s:
        # 所有 chat_assets 都进 index（缩略图 sha 不会误匹配 raw_payload.data_url，
        # 因 raw_payload 中存的是 aget_asset 返回的主资产 bytes，sha 与缩略图不同）
        rows = (await s.execute(
            select(ChatAsset.id, ChatAsset.enterprise_id, ChatAsset.user_id, ChatAsset.sha256)
        )).all()
    logger.info("chat_assets rows to index: %d", len(rows))
    for r in rows:
        eid = r.enterprise_id
        asset_id = r.id
        key = build_asset_key(eid, r.user_id, r.sha256, asset_id)
        try:
            content_obj = await backend.get(key)
            data = content_obj[0] if isinstance(content_obj, tuple) else content_obj
        except Exception as e:
            logger.warning(
                "skip asset=%s (storage read failed): %s",
                asset_id[:8], e,
            )
            continue
        clean_sha = hashlib.sha256(data).hexdigest()
        logger.info(
            "  asset eid=%s id=%s stored_sha=%s clean_sha=%s bytes=%d",
            eid, asset_id[:8], r.sha256[:12], clean_sha[:12], len(data),
        )
        out[(eid, clean_sha)] = asset_id
    logger.info("clean_sha index built: %d entries", len(out))
    return out


async def _afetch_candidates() -> list[ChatMessage]:
    """粗筛含 data URL 的消息（raw_payload JSON 中含 'data:image'）。"""
    async with async_session_factory() as s:
        stmt = select(ChatMessage).where(
            text("CAST(raw_payload AS CHAR) LIKE '%data:image%'"),
        )
        rows = (await s.execute(stmt)).scalars().all()
        return list(rows)


async def _areplace_data_urls_in_content(
    content: Any,
    clean_sha_index: dict[tuple[int, str], str],
    enterprise_id: int,
) -> int:
    """in-place 替换 content list 中的 data URL；返替换数。"""
    if not isinstance(content, list):
        return 0

    replaced = 0
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "image_url":
            continue
        url = (part.get("image_url") or {}).get("url", "")
        if not isinstance(url, str):
            continue
        m = _DATA_URL_RE.match(url)
        if not m:
            continue
        try:
            raw_bytes = base64.b64decode(m.group(2))
        except Exception as e:
            logger.warning("base64 decode failed, skip: %s", e)
            continue
        sha = hashlib.sha256(raw_bytes).hexdigest()
        logger.info(
            "  msg eid=%s data_url sha=%s bytes=%d matched=%s",
            enterprise_id, sha[:12], len(raw_bytes),
            bool(clean_sha_index.get((enterprise_id, sha))),
        )
        asset_id = clean_sha_index.get((enterprise_id, sha))
        if not asset_id:
            continue
        part["image_url"] = {"url": f"asset://{asset_id}"}
        replaced += 1
    return replaced


async def _amigrate_one(
    msg: ChatMessage,
    clean_sha_index: dict[tuple[int, str], str],
    apply: bool,
) -> int:
    """单条消息修复；返替换数。"""
    raw = msg.raw_payload
    if not isinstance(raw, dict):
        return 0
    content = raw.get("content")
    if not isinstance(content, list):
        return 0
    n = await _areplace_data_urls_in_content(
        content, clean_sha_index, msg.enterprise_id,
    )
    if n == 0:
        return 0
    raw["content"] = content  # 已 in-place 改过；显式回写便于序列化
    if apply:
        try:
            async with async_session_factory() as s:
                async with s.begin():
                    await s.execute(
                        update(ChatMessage).where(
                            ChatMessage.id == msg.id,
                            ChatMessage.enterprise_id == msg.enterprise_id,
                        ).values(raw_payload=raw)
                    )
        except SQLAlchemyError as e:
            logger.error("UPDATE failed msg_id=%s: %s", msg.id, e)
            return 0
    return n


async def _main(apply: bool) -> int:
    try:
        # 第 1 步：建 (eid, clean_sha) → asset_id 映射
        clean_sha_index = await _abuild_clean_sha_index()
        if not clean_sha_index:
            logger.warning("empty clean_sha index; nothing to match against")

        # 第 2 步：扫消息
        logger.info("scan chat_messages.raw_payload for data: URLs (apply=%s)...", apply)
        candidates = await _afetch_candidates()
        logger.info("candidates: %d rows", len(candidates))

        total_replaced = 0
        msgs_touched = 0
        by_eid: dict[int, int] = {}
        by_eid_missed: dict[int, int] = {}

        for msg in candidates:
            n = await _amigrate_one(msg, clean_sha_index, apply)
            if n > 0:
                total_replaced += n
                msgs_touched += 1
                by_eid[msg.enterprise_id] = by_eid.get(msg.enterprise_id, 0) + n
            else:
                # 没替换：可能资产已删 / sha 不匹配；记 misses
                content = (msg.raw_payload or {}).get("content") if isinstance(msg.raw_payload, dict) else None
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "image_url":
                            url = (part.get("image_url") or {}).get("url", "")
                            if isinstance(url, str) and url.startswith("data:"):
                                by_eid_missed[msg.enterprise_id] = by_eid_missed.get(msg.enterprise_id, 0) + 1

        logger.info("=" * 60)
        logger.info("messages touched: %d", msgs_touched)
        logger.info("data URLs replaced: %d", total_replaced)
        for eid, n in sorted(by_eid.items()):
            logger.info("  enterprise_id=%s: %d replaced", eid, n)
        if by_eid_missed:
            logger.warning(
                "data URLs NOT replaced (asset deleted?): %d",
                sum(by_eid_missed.values()),
            )
            for eid, n in sorted(by_eid_missed.items()):
                logger.warning("  enterprise_id=%s: %d unmatched", eid, n)
        if not apply:
            logger.info("[dry-run] no DB writes; re-run with --apply to commit")
        return 0
    finally:
        try:
            await engine.dispose()
        except Exception as e:
            logger.debug("engine dispose skipped: %s", e)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true",
        help="真正执行 UPDATE；缺省仅 dry-run",
    )
    args = parser.parse_args()
    try:
        rc = asyncio.run(_main(apply=args.apply))
    except SQLAlchemyError as e:
        logger.exception("SQL error: %s", e)
        rc = 2
    sys.exit(rc)
