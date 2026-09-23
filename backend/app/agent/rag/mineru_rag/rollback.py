"""失败回滚：ingest 任一步抛异常时，清掉已写的 Milvus rows + 磁盘文件。

幂等：多次调用同一 document_id 不报错（Milvus delete 不存在的行返回空，
shutil.rmtree(missing_ok=True) 不报错）。
"""
from __future__ import annotations

import logging

from app.agent.rag.mineru_rag import repository as repo
from app.agent.rag.mineru_rag import raw_files
from app.agent.rag.mineru_rag.milvus_client import get_async_milvus_client, get_milvus_client

logger = logging.getLogger(__name__)


def rollback_ingest_sync(document_id: int, *, drop_files: bool = True) -> None:
    """同步回滚；Milvus 先删 → 再删磁盘（缺失也不报错）。"""
    doc_id = int(document_id)
    try:
        client = get_milvus_client()
        repo.delete_by_document(client, doc_id)
    except Exception:
        logger.exception("rollback: delete milvus rows failed (swallowed): doc_id=%d", doc_id)
    if drop_files:
        try:
            raw_files.cleanup_document(doc_id)
        except Exception:
            logger.exception("rollback: cleanup raw_files failed (swallowed): doc_id=%d", doc_id)
    logger.warning("rollback completed: doc_id=%d drop_files=%s", doc_id, drop_files)


async def rollback_ingest(document_id: int, *, drop_files: bool = True) -> None:
    """异步回滚（推荐路径）。"""
    doc_id = int(document_id)
    try:
        client = await get_async_milvus_client()
        await repo.adelete_by_document(client, doc_id)
    except Exception:
        logger.exception(
            "rollback: async delete milvus rows failed (swallowed): doc_id=%d", doc_id
        )
    if drop_files:
        try:
            raw_files.cleanup_document(doc_id)
        except Exception:
            logger.exception(
                "rollback: cleanup raw_files failed (swallowed): doc_id=%d", doc_id
            )
    logger.warning(
        "rollback completed (async): doc_id=%d drop_files=%s", doc_id, drop_files
    )
