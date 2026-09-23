"""dev 工具：drop 旧 mineru_rag Milvus collection 触发新 schema 重建。

适用场景：
- 旧 collection（v1，无 enterprise_id / category_id 字段）
- schema_version 不匹配（pymilvus 内置 schema_version 探测在 dev 会自动 drop，
  但有时候需要手动跑此脚本确认）

⚠ 危险操作：drop 不可逆；prod 禁止直接跑（需先数据导出 + 重传）。

全程用同步 MilvusClient：pymilvus 2.5.x 的 AsyncMilvusClient 没有
has_collection / describe_collection / get_collection_stats（控制面方法面窄，
仅承担 insert/search/query/delete 数据面），脚本类控制面操作一律 sync。

用法：
    uv run python -m app.agent.defense.migrations.rebuild_mineru_collections            # dry-run
    uv run python -m app.agent.defense.migrations.rebuild_mineru_collections --apply    # 真正执行
"""
from __future__ import annotations

import argparse
import logging
import sys

from app.agent.rag.mineru_rag import repository as repo
from app.agent.rag.mineru_rag.schemas import SCHEMA_VERSION
from app.core.config import settings
from app.agent.rag.mineru_rag.milvus_client import get_milvus_client

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def _describe(client, name: str) -> dict | None:
    """读 collection 描述（含 properties.schema_version）；不存在返 None。"""
    if not client.has_collection(collection_name=name):
        return None
    try:
        return client.describe_collection(collection_name=name)
    except Exception as e:
        logger.warning("describe_collection %s failed: %s", name, e)
        return None


def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    logger.info("expected schema_version: %s", SCHEMA_VERSION)

    try:
        client = get_milvus_client()
    except Exception as e:
        logger.exception("milvus unavailable: %s", e)
        return 3

    for name in (settings.mineru_rag_chapter_coll, settings.mineru_rag_sentence_coll):
        desc = _describe(client, name)
        if desc is None:
            logger.info("[skip] %s not exists (will be auto-created on next ingest)", name)
            continue

        props = desc.get("properties", {}) if isinstance(desc, dict) else {}
        current_ver = props.get("schema_version", "1") if isinstance(props, dict) else "1"
        row_count = 0
        try:
            stats = client.get_collection_stats(collection_name=name)
            row_count = int(stats.get("row_count", 0))
        except Exception:
            pass

        logger.info(
            "[%s] schema_version=%s rows=%d → %s",
            name, current_ver, row_count,
            "DROP" if str(current_ver) != str(SCHEMA_VERSION) else "KEEP (version matches)",
        )

        if str(current_ver) == str(SCHEMA_VERSION):
            continue

        if apply:
            repo.drop_collection(client, name)
            logger.info("[dropped] %s (will be re-created with v%s on next ingest)",
                        name, SCHEMA_VERSION)
        else:
            logger.info("[dry-run] would drop %s", name)

    logger.info("done")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="真正执行 drop（默认 dry-run）")
    parser.add_argument("--dry-run", action="store_true", help="仅打印（默认）")
    args = parser.parse_args()
    return _main(apply=args.apply)


if __name__ == "__main__":
    sys.exit(main())
