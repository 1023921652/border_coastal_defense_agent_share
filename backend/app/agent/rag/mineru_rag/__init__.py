"""MinerU RAG 子包入口。

导出：
- service 函数：aparse_preview / aparse_and_ingest / ahierarchical_search /
  afulltext_search / alist_documents / adelete_document / adelete_documents
- rollback / tasks 工具（供异步任务后台调）
- LangChain tools（lifespan 注入用）
"""
from __future__ import annotations

from app.agent.rag.mineru_rag.rollback import rollback_ingest
from app.agent.rag.mineru_rag.service import (
    adelete_document,
    adelete_documents,
    afulltext_search,
    ahierarchical_search,
    alist_documents,
    aparse_and_ingest,
    aparse_preview,
)

__all__ = [
    "aparse_preview",
    "aparse_and_ingest",
    "ahierarchical_search",
    "afulltext_search",
    "alist_documents",
    "adelete_document",
    "adelete_documents",
    "rollback_ingest",
]
