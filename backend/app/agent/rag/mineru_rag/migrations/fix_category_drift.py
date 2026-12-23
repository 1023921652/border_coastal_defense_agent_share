"""prod 一次性迁移脚本：修复 MinerU RAG 跨知识库重复上传造成的 MySQL↔Milvus category_id 漂移。

背景：
    旧逻辑 dedup 命中时通过 fire-and-forget 把 MySQL.category_id 改成新库 ID，
    但 Milvus 章节仍指向旧库 ID → list（走 Milvus）与 count（走 MySQL）数据源不一致。
    新代码 dedup 命中后零写入，list 改为 MySQL-first，但历史脏数据需要批量修复。

修复规则（MySQL 是结构真相源，除非 MySQL 为 NULL）：
    1. MySQL.category_id 非 NULL：
       - Milvus chapter.category_id != MySQL.category_id → 重写 Milvus（以 MySQL 为准）
       - sentence 集合同步处理
    2. MySQL.category_id IS NULL（孤儿 / 历史脏数据）：
       - 读 Milvus chapter.category_id 回填 MySQL
       - Milvus 端不动

附加任务：迁移旧全局 dedup key `mineru:dedup:{sha}` → per-enterprise `mineru:dedup:{eid}:{sha}`
    旧 dedup 命中后已自动迁移（task_store.get_dedup_document_id 回退逻辑），
    但本脚本主动扫描所有现存旧 key，批量迁移，TTL 续 30 天。

用法：
    uv run python -m app.agent.rag.mineru_rag.migrations.fix_category_drift            # dry-run
    uv run python -m app.agent.rag.mineru_rag.migrations.fix_category_drift --apply    # 执行

幂等性：脚本可重跑；漂移已修正的文档再次扫描 affected_rows=0。

风险：
    - Milvus delete + insert 比纯 update 慢；500 行/批 + 批间 sleep 控制 QPS
    - 迁移期间若用户正在上传同 sha 文档，可能触发竞态；建议低峰期执行
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.agent.rag.mineru_rag.milvus_client import get_async_milvus_client
from app.db.mysql.session import async_session_factory
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


BATCH_SIZE = 500  # MySQL 扫描批次
INTER_BATCH_SLEEP_SEC = 0.1  # 批间 sleep，控制 Milvus QPS
DEDUP_PREFIX_LEGACY = "mineru:dedup:"
DEDUP_PREFIX_PER_EID = "mineru:dedup:"  # + "{eid}:{sha}"
DEDUP_TTL_SEC = 30 * 86400


# ==========================================
# 统计
# ==========================================
@dataclass
class MigrationStats:
    scanned_docs: int = 0
    milvus_rewritten_docs: int = 0  # 至少 1 个 chapter/sentence 被重写的 doc 数
    mysql_backfilled_docs: int = 0  # MySQL NULL 被回填的 doc 数
    already_consistent_docs: int = 0  # 本就一致的 doc 数
    chapters_deleted: int = 0
    chapters_inserted: int = 0
    sentences_deleted: int = 0
    sentences_inserted: int = 0
    failed_docs: list[tuple[int, int, str]] = field(default_factory=list)  # (eid, did, err)
    legacy_dedup_keys_scanned: int = 0
    legacy_dedup_keys_migrated: int = 0


# ==========================================
# 工具：探测 / 扫描
# ==========================================
async def _table_exists(conn, table: str) -> bool:
    r = await conn.execute(
        text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = :t"
        ),
        {"t": table},
    )
    return r.scalar() == 1


async def _fetch_doc_batch(conn, offset: int, limit: int) -> list[dict]:
    """按主键 id 分页扫描 mineru_documents。"""
    r = await conn.execute(
        text(
            "SELECT enterprise_id, document_id, document_title, category_id "
            "FROM mineru_documents "
            "ORDER BY id "
            "LIMIT :lim OFFSET :off"
        ),
        {"lim": limit, "off": offset},
    )
    rows = r.mappings().all()
    return [dict(r) for r in rows]


# ==========================================
# 核心：单 doc 修复
# ==========================================
async def _fix_single_doc(
    client,
    eid: int,
    did: int,
    mysql_cat_id: Optional[int],
    stats: MigrationStats,
    apply: bool,
) -> None:
    """对单个 (eid, did) 执行漂移检测与修复。

    Milvus 端逻辑（仅当 mysql_cat_id 非 NULL 时触发）：
      - 查 chapters / sentences
      - 筛出 category_id != mysql_cat_id 的行
      - delete-by-filter + insert（保留原行字段，仅改 category_id）
    """
    if mysql_cat_id is None:
        # MySQL NULL：尝试用 Milvus 反向回填
        await _backfill_mysql_from_milvus(client, eid, did, stats, apply)
        return

    target_cat = int(mysql_cat_id)

    # ---- chapter collection ----
    chapters = await client.query(
        collection_name=settings.mineru_rag_chapter_coll,
        filter=f"enterprise_id == {eid} and document_id == {did}",
        output_fields=[
            "category_id", "chapter_id", "document_id", "document_title",
            "chapter_title", "language", "chapter_text", "char_count",
            "tables", "images",
        ],
    )
    drift_chapters = [c for c in chapters if int(c.get("category_id", -999)) != target_cat]

    # ---- sentence collection ----
    sentences = await client.query(
        collection_name=settings.mineru_rag_sentence_coll,
        filter=f"enterprise_id == {eid} and document_id == {did}",
        output_fields=[
            "category_id", "chapter_id", "document_id", "document_title",
            "chapter_title", "chunk_text", "dense_vector",
            "chunk_index", "char_count",
        ],
    )
    drift_sentences = [s for s in sentences if int(s.get("category_id", -999)) != target_cat]

    if not drift_chapters and not drift_sentences:
        stats.already_consistent_docs += 1
        return

    if not apply:
        # dry-run：仅计数，不执行
        stats.milvus_rewritten_docs += 1
        stats.chapters_deleted += len(drift_chapters)
        stats.chapters_inserted += len(drift_chapters)
        stats.sentences_deleted += len(drift_sentences)
        stats.sentences_inserted += len(drift_sentences)
        logger.info(
            "[dry-run] eid=%d did=%d would rewrite %d chapters + %d sentences to cat=%d",
            eid, did, len(drift_chapters), len(drift_sentences), target_cat,
        )
        return

    # ---- 应用：chapter 先删后插 ----
    if drift_chapters:
        # 删（用复合 filter 防 cross-doc 误删）
        await client.delete(
            collection_name=settings.mineru_rag_chapter_coll,
            filter=(
                f"enterprise_id == {eid} and document_id == {did} and "
                f"chapter_id in [{','.join(str(int(c['chapter_id'])) for c in drift_chapters)}]"
            ),
        )
        stats.chapters_deleted += len(drift_chapters)
        # 插（category_id 改为 target；sparse_vector 由 Milvus BM25 Function 自动生成）
        new_chapter_rows = []
        for c in drift_chapters:
            c["enterprise_id"] = eid
            c["category_id"] = target_cat
            # 移除函数生成字段（Milvus 不允许显式写 sparse_vector）
            c.pop("sparse_vector", None)
            # 移除 auto-id PK（让 Milvus 重新生成）
            c.pop("id", None)
            new_chapter_rows.append(c)
        if new_chapter_rows:
            await client.insert(collection_name=settings.mineru_rag_chapter_coll, data=new_chapter_rows)
            stats.chapters_inserted += len(new_chapter_rows)

    # ---- 应用：sentence 先删后插 ----
    if drift_sentences:
        await client.delete(
            collection_name=settings.mineru_rag_sentence_coll,
            filter=(
                f"enterprise_id == {eid} and document_id == {did} and "
                f"chapter_id in [{','.join(str(int(s['chapter_id'])) for s in drift_sentences)}]"
            ),
        )
        stats.sentences_deleted += len(drift_sentences)
        new_sentence_rows = []
        for s in drift_sentences:
            s["enterprise_id"] = eid
            s["category_id"] = target_cat
            s.pop("id", None)
            new_sentence_rows.append(s)
        if new_sentence_rows:
            await client.insert(collection_name=settings.mineru_rag_sentence_coll, data=new_sentence_rows)
            stats.sentences_inserted += len(new_sentence_rows)

    stats.milvus_rewritten_docs += 1
    logger.info(
        "eid=%d did=%d rewrote %d chapters + %d sentences to cat=%d",
        eid, did, len(drift_chapters), len(drift_sentences), target_cat,
    )


async def _backfill_mysql_from_milvus(
    client, eid: int, did: int, stats: MigrationStats, apply: bool
) -> None:
    """MySQL.category_id IS NULL 时读 Milvus chapter.category_id 回填 MySQL。

    取该 doc 第一个 chapter 的 category_id（同 doc 内 category_id 一致是 invariant）。
    若 Milvus 也无 chapter → 真孤儿，跳过（依赖孤儿 GC 后续清理）。
    """
    chapters = await client.query(
        collection_name=settings.mineru_rag_chapter_coll,
        filter=f"enterprise_id == {eid} and document_id == {did}",
        output_fields=["category_id"],
    )
    if not chapters:
        # 真 orphan（MySQL 有行，Milvus 无 chapter）；跳过等孤儿 GC
        return
    milvus_cat = chapters[0].get("category_id")
    if milvus_cat is None:
        return
    milvus_cat = int(milvus_cat)

    if not apply:
        logger.info(
            "[dry-run] eid=%d did=%d would backfill MySQL.category_id=%d (from Milvus)",
            eid, did, milvus_cat,
        )
        stats.mysql_backfilled_docs += 1
        return

    async with async_session_factory() as s:
        async with s.begin():
            await s.execute(
                text(
                    "UPDATE mineru_documents SET category_id = :cat, updated_at = NOW() "
                    "WHERE enterprise_id = :eid AND document_id = :did AND category_id IS NULL"
                ),
                {"cat": milvus_cat, "eid": eid, "did": did},
            )
    stats.mysql_backfilled_docs += 1
    logger.info("eid=%d did=%d backfilled MySQL.category_id=%d", eid, did, milvus_cat)


# ==========================================
# Redis dedup key 迁移
# ==========================================
async def _migrate_legacy_dedup_keys(stats: MigrationStats, apply: bool) -> None:
    """扫描 `mineru:dedup:{sha}`（旧全局 key）→ `mineru:dedup:{eid}:{sha}`。

    旧 key 中存的是 document_id（int），不含 eid 信息；
    我们需要按 (eid, did) 反查 MySQL 找到对应 enterprise_id。

    如果同一 document_id 在 MySQL 多 enterprise 都存在（理论不可能，唯一键约束），
    取第一个；找不到 owner 的 key 跳过（30 天 TTL 后自然过期）。
    """
    # SCAN 旧 key（带前缀但不能精确匹配 per-eid 前缀，需排除 "{eid}:" 形态）
    legacy_keys: list[str] = []
    async for k in str_redis_client.scan_iter(match="mineru:dedup:*", count=200):
        # 排除 per-eid 形态（含冒号分隔的 eid 段）
        # mineru:dedup:{sha} 形态：去掉前缀后不应再含冒号
        suffix = k[len(DEDUP_PREFIX_LEGACY):]
        if ":" in suffix:
            continue  # per-eid 形态
        legacy_keys.append(k)

    stats.legacy_dedup_keys_scanned = len(legacy_keys)
    if not legacy_keys:
        return

    logger.info("found %d legacy dedup keys to migrate", len(legacy_keys))

    for key in legacy_keys:
        sha = key[len(DEDUP_PREFIX_LEGACY):]
        doc_id_str = await str_redis_client.get(key)
        if not doc_id_str:
            continue
        try:
            doc_id = int(doc_id_str)
        except ValueError:
            logger.warning("skip legacy dedup key %s: invalid doc_id %r", key, doc_id_str)
            continue

        # 反查 owner eid
        async with async_session_factory() as s:
            r = await s.execute(
                text(
                    "SELECT enterprise_id FROM mineru_documents "
                    "WHERE document_id = :did LIMIT 1"
                ),
                {"did": doc_id},
            )
            row = r.first()
        if not row:
            # doc 已删 / owner 丢失；跳过让旧 key TTL 过期
            continue
        eid = int(row[0])
        new_key = f"{DEDUP_PREFIX_PER_EID}{eid}:{sha}"

        if not apply:
            logger.info("[dry-run] would migrate %s → %s", key, new_key)
            stats.legacy_dedup_keys_migrated += 1
            continue

        # 写新 key + 删旧 key（保留 TTL）
        await str_redis_client.set(new_key, str(doc_id), ex=DEDUP_TTL_SEC)
        await str_redis_client.delete(key)
        stats.legacy_dedup_keys_migrated += 1

    logger.info(
        "legacy dedup migration: %d/%d migrated",
        stats.legacy_dedup_keys_migrated, stats.legacy_dedup_keys_scanned,
    )


# ==========================================
# 主入口
# ==========================================
async def _run(apply: bool) -> MigrationStats:
    stats = MigrationStats()

    async with async_session_factory() as s:
        # s.begin() 返回 AsyncSessionTransaction（无 execute）——须用 session 本身
        if not await _table_exists(s, "mineru_documents"):
            logger.error("mineru_documents table not found; aborting")
            sys.exit(2)

    client = await get_async_milvus_client()

    offset = 0
    while True:
        async with async_session_factory() as s:
            async with s.begin():
                batch = await _fetch_doc_batch(s, offset, BATCH_SIZE)
        if not batch:
            break
        offset += len(batch)

        for row in batch:
            eid = int(row["enterprise_id"])
            did = int(row["document_id"])
            mysql_cat = row["category_id"]
            mysql_cat_int = int(mysql_cat) if mysql_cat is not None else None
            stats.scanned_docs += 1
            try:
                await _fix_single_doc(client, eid, did, mysql_cat_int, stats, apply)
            except Exception as e:
                logger.warning("eid=%d did=%d fix failed: %s", eid, did, e)
                stats.failed_docs.append((eid, did, str(e)[:200]))

        if INTER_BATCH_SLEEP_SEC > 0:
            await asyncio.sleep(INTER_BATCH_SLEEP_SEC)

    # Redis dedup key 迁移
    try:
        await _migrate_legacy_dedup_keys(stats, apply)
    except Exception as e:
        logger.warning("legacy dedup key migration failed (non-fatal): %s", e)

    return stats


def _print_stats(stats: MigrationStats, apply: bool) -> None:
    mode = "APPLY" if apply else "DRY-RUN"
    logger.info("=" * 60)
    logger.info("migration finished (%s)", mode)
    logger.info("=" * 60)
    logger.info("docs scanned:           %d", stats.scanned_docs)
    logger.info("docs already consistent:%d", stats.already_consistent_docs)
    logger.info("docs Milvus rewritten:  %d", stats.milvus_rewritten_docs)
    logger.info("docs MySQL backfilled:  %d", stats.mysql_backfilled_docs)
    logger.info("chapters deleted:       %d", stats.chapters_deleted)
    logger.info("chapters inserted:      %d", stats.chapters_inserted)
    logger.info("sentences deleted:      %d", stats.sentences_deleted)
    logger.info("sentences inserted:     %d", stats.sentences_inserted)
    logger.info("legacy dedup scanned:   %d", stats.legacy_dedup_keys_scanned)
    logger.info("legacy dedup migrated:  %d", stats.legacy_dedup_keys_migrated)
    if stats.failed_docs:
        logger.warning("FAILED docs (%d):", len(stats.failed_docs))
        for eid, did, err in stats.failed_docs[:20]:
            logger.warning("  eid=%d did=%d: %s", eid, did, err)


def main() -> None:
    parser = argparse.ArgumentParser(description="fix MinerU RAG category drift")
    parser.add_argument(
        "--apply", action="store_true",
        help="真正执行迁移；不带此参数为 dry-run",
    )
    args = parser.parse_args()

    try:
        stats = asyncio.run(_run(args.apply))
        _print_stats(stats, args.apply)
    except (SQLAlchemyError, RuntimeError) as e:
        logger.exception("migration aborted: %s", e)
        sys.exit(1)

    # dry-run 提示
    if not args.apply:
        logger.info("dry-run 完成；确认无误后加 --apply 执行")


if __name__ == "__main__":
    main()
