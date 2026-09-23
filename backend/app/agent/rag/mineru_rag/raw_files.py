"""原文件 + 图片落盘 / 读取 / 清理。

目录布局（v9）：
    app/rag/raw_files/{document_id}/
      ├── {purified_filename}         # 已净化的原文件名
      ├── meta.json                   # 含 content_sha256 / status / 时间戳
      ├── document.md                 # MinerU 输出的完整 markdown（保真表格/图片位置）
      └── images/
          ├── <sha1>.jpg              # 同 sha 文档内只落一份
          └── <sha2>.jpg

所有路径校验走 `app.agent.rag.parser._paths.safe_resolve`，防目录穿越。
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

from app.agent.rag.parser._paths import safe_resolve, validate_document_id, validate_image_sha
from app.core.config import settings
from app.core.time import now_bj_aware

logger = logging.getLogger(__name__)


def _base_dir() -> Path:
    p = Path(settings.mineru_raw_files_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _doc_dir(document_id: int) -> Path:
    doc_id = validate_document_id(document_id)
    d = _base_dir() / str(doc_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _images_dir(document_id: int) -> Path:
    d = _doc_dir(document_id) / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _meta_path(document_id: int) -> Path:
    return _doc_dir(document_id) / "meta.json"


def _now_bj_iso() -> str:
    """北京墙上时间 aware ISO（'+08:00' 后缀），与 auth/schemas.BjDatetime 同形态。"""
    return now_bj_aware().isoformat()


# ==========================================
# 原文件
# ==========================================
def save_original(
    *,
    file_bytes: bytes,
    purified_filename: str,
    mime_type: str,
    document_id: int,
    content_sha256: str,
    extra_meta: dict[str, Any] | None = None,
) -> Path:
    """落盘原文件 + 写 meta.json（status=pending）。

    `purified_filename` 必须已经过 `validate_upload` 净化；此处仅做最末一道 basename 校验。
    meta.json 字段见 plan v9（含 content_sha256 / status / 时间戳）。
    """
    doc_id = validate_document_id(document_id)
    pure = Path(purified_filename).name  # 末道保险：去路径前缀
    if not pure:
        raise ValueError(f"invalid purified_filename: {purified_filename!r}")

    target = safe_resolve(_base_dir(), doc_id, pure)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 将数据写入文件中
    target.write_bytes(file_bytes)

    meta: dict[str, Any] = {
        "document_id": doc_id,
        "document_title": (extra_meta or {}).get("document_title", ""),
        "original_filename": purified_filename,
        "purified_filename": pure,
        "mime_type": mime_type,
        "size_bytes": len(file_bytes),
        "content_sha256": content_sha256,
        "uploaded_at": _now_bj_iso(),
        "mineru_backend": settings.mineru_backend,
        "chapter_count": (extra_meta or {}).get("chapter_count", 0),
        "table_count": (extra_meta or {}).get("table_count", 0),
        "image_count": (extra_meta or {}).get("image_count", 0),
        # 标记后续由 save_markdown 写入的 .md 文件名（便于运维 / admin 工具发现）；
        # 真正存在性以 read_markdown 返回值为准（None = 未落盘 / 已删）
        "markdown_file": "document.md",
        "status": "pending",
    }
    _meta_path(doc_id).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info(
        "saved original: doc_id=%d file=%r size=%d sha256=%s",
        doc_id, pure, len(file_bytes), content_sha256[:12],
    )
    return target


def finalize_meta(
    document_id: int,
    *,
    status: str,
    updates: dict[str, Any] | None = None,
) -> None:
    """入库完成后更新 meta（status + inserted_at + 字段合并）。"""
    doc_id = validate_document_id(document_id)
    meta = read_meta(doc_id) or {}
    meta["status"] = status
    meta["inserted_at"] = _now_bj_iso()
    if updates:
        meta.update(updates)
    _meta_path(doc_id).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def read_meta(document_id: int) -> dict[str, Any] | None:
    """读 meta.json；不存在返回 None。"""
    doc_id = validate_document_id(document_id)
    p = _meta_path(doc_id)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("read_meta failed: doc_id=%d", doc_id)
        return None


def read_original(document_id: int) -> tuple[Path, dict[str, Any]] | None:
    """返回 (原文件绝对路径, meta_dict)；不存在返回 None。"""
    meta = read_meta(document_id)
    if not meta:
        return None
    pure = meta.get("purified_filename") or meta.get("original_filename")
    if not pure:
        return None
    target = safe_resolve(_base_dir(), document_id, pure)
    if not target.is_file():
        return None
    return target, meta


# ==========================================
# MinerU 输出的完整 markdown（保真表格 / 图片位置）
# ==========================================
# 与 extract_raw_markdown 一致：5 MiB 上限保护（防异常大文档撑爆磁盘 / 内存）
_MARKDOWN_MAX_BYTES = 5 * 1024 * 1024
_MARKDOWN_FILENAME = "document.md"


def save_markdown(
    *,
    document_id: int,
    markdown: str,
) -> Path:
    """原子落盘 MinerU 输出的完整 markdown。

    路径：`raw_files/{document_id}/document.md`
    写入策略：`.tmp` + `os.replace`，防中途崩溃留半个文件（与 manifest 原子写同模式）。
    超过 5 MiB 截断 + WARN（与 `extract_raw_markdown` 上限一致），不抛错。
    """
    import os

    doc_id = validate_document_id(document_id)
    if not markdown:
        raise ValueError("markdown must be non-empty")

    target = safe_resolve(_base_dir(), doc_id, _MARKDOWN_FILENAME)
    target.parent.mkdir(parents=True, exist_ok=True)

    payload = markdown.encode("utf-8")
    truncated = False
    if len(payload) > _MARKDOWN_MAX_BYTES:
        payload = payload[:_MARKDOWN_MAX_BYTES]
        truncated = True

    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, target)

    if truncated:
        logger.warning(
            "save_markdown truncated doc_id=%d size>%dMiB",
            doc_id, _MARKDOWN_MAX_BYTES // (1024 * 1024),
        )
    logger.info(
        "saved markdown: doc_id=%d bytes=%d truncated=%s",
        doc_id, len(payload), truncated,
    )
    return target


def read_markdown(document_id: int) -> str | None:
    """读取落盘的 document.md；不存在返回 None（用于端点 fallback 判定）。"""
    doc_id = validate_document_id(document_id)
    target = safe_resolve(_base_dir(), doc_id, _MARKDOWN_FILENAME)
    if not target.is_file():
        return None
    try:
        return target.read_text(encoding="utf-8")
    except Exception:
        logger.exception("read_markdown failed: doc_id=%d", doc_id)
        return None


# ==========================================
# 图片
# ==========================================
def save_images(
    images_mapping: dict[str, bytes],
    document_id: int,
) -> list[tuple[str, str]]:
    """落盘图片，返回 [(sha, relative_path), ...]。

    **幂等**：同 sha 已存在则跳过写入（覆盖也不会出错，但避免无谓 IO）。
    `relative_path` 是相对项目根的字符串（便于写进 Milvus images JSON）。
    """
    doc_id = validate_document_id(document_id)
    images_dir = _images_dir(doc_id)
    results: list[tuple[str, str]] = []

    # 项目根 = settings.mineru_raw_files_dir 向上 3 级（app/rag/raw_files → backend/）
    project_root = Path(settings.mineru_raw_files_dir).resolve().parents[2]

    for sha, blob in images_mapping.items():
        try:
            sha_clean = validate_image_sha(sha)
        except ValueError:
            logger.warning("skip image with invalid sha: %r", sha)
            continue
        # MinerU 原始格式是 jpg（即使源是 png，pipeline 输出仍统一编码为 jpg）
        target = images_dir / f"{sha_clean}.jpg"
        # is_file()检查 target 路径在文件系统中是否指向一个已存在的“常规文件”
        if not target.is_file():
            target.write_bytes(blob)
        rel_str = str(target.resolve().relative_to(project_root)).replace("\\", "/")
        results.append((sha_clean, rel_str))
    logger.info(
        "saved images: doc_id=%d unique_count=%d", doc_id, len(results),
    )
    return results


def read_image(document_id: int, image_sha: str) -> Path | None:
    """读取图片绝对路径；不存在返回 None。"""
    doc_id = validate_document_id(document_id)
    sha = validate_image_sha(image_sha)
    target = safe_resolve(_base_dir(), doc_id, "images", f"{sha}.jpg")
    if not target.is_file():
        return None
    return target


# ==========================================
# 清理（回滚 / 删除）
# ==========================================
def cleanup_document(document_id: int) -> None:
    """删 raw_files/{document_id}/ 整个目录；幂等（不存在直接返回）。"""
    doc_id = validate_document_id(document_id)
    target = _base_dir() / str(doc_id)
    if not target.exists():
        return
    shutil.rmtree(target)
    logger.info("cleaned up raw_files: doc_id=%d", doc_id)
