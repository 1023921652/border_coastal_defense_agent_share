"""MinerU 文档解析子包（可被 mineru_rag / 未来 document_rag 复用）。

对外只暴露高阶入口 `parse_upload` 和核心 DTO：
- `parse_upload(file_bytes, filename, mime, document_title)` → `ParseResult`
  一站式：校验 → 调 MinerU → 适配为 chapters
- `validate_upload(...)` → 净化后的 filename（入口最早处调用）

内部模块（client / adapter / models / _zip / _security / _paths）不直接 import。
"""
from __future__ import annotations

from app.agent.rag.parser.adapter import adapt
from app.agent.rag.parser.client import call_mineru
from app.agent.rag.parser.models import (
    ChapterDraft,
    ImageInline,
    ParseResult,
    TableInline,
)
from app.agent.rag.parser._security import validate_upload

__all__ = [
    "adapt",
    "call_mineru",
    "validate_upload",
    "ParseResult",
    "ChapterDraft",
    "TableInline",
    "ImageInline",
]
