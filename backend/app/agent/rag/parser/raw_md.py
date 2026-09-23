"""读取 MinerU ZIP 内的原始 .md 文件 + images/* 字节。

与 `_zip.py::extract_content_list` 区别：
- extract_content_list：取 `*_content_list.json`（结构化 block，供 adapter 切章节用）
- 本模块：直接取 `.md` 文件原文 + 图片字节（不做切分，供「文档浏览」预览用）

MinerU ZIP 实际包含的文件（按 backend 输出而异）：
- `{stem}.md`：MinerU 输出的完整 markdown（含表格 HTML 标签）
- `{stem}_content_list.json` / `_content_list_v2.json`：结构化 block
- `images/{sha}.jpg`：解析出的图片，文件名为内容 sha
"""
from __future__ import annotations

import io
import logging
import zipfile

logger = logging.getLogger(__name__)

# 单 ZIP 内 .md 文件大小上限（防御性，MinerU 输出典型 < 1MB）
_MD_MAX_BYTES = 5 * 1024 * 1024


def extract_raw_markdown(zip_bytes: bytes) -> str:
    """从 ZIP 内取第一个 .md 文件内容（排除 `_content_list*` 等辅助文件）。

    无 .md 文件抛 ValueError；多个时 WARN 并取第一个。
    """
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = zf.namelist()
        # 排除 `_content_list*` 等以下划线开头的辅助文件；它们不带 .md 后缀，
        # 但保留过滤逻辑防御未来 MinerU 输出格式变化
        candidates = [
            n for n in names
            if n.lower().endswith(".md")
            and not n.rsplit("/", 1)[-1].startswith("_")
        ]
        if not candidates:
            raise ValueError(
                f"no markdown file in mineru zip; files={names[:5]}..."
            )
        if len(candidates) > 1:
            logger.warning(
                "multiple markdown files in zip: %s; using first", candidates
            )
        with zf.open(candidates[0]) as f:
            raw = f.read(_MD_MAX_BYTES + 1)
        if len(raw) > _MD_MAX_BYTES:
            raise ValueError(
                f"markdown file too large: {len(raw)} > {_MD_MAX_BYTES}"
            )
        return raw.decode("utf-8", errors="replace")


def extract_raw_images(zip_bytes: bytes) -> dict[str, bytes]:
    """从 ZIP 内 `images/` 目录读取所有图片字节，返回 `{sha: bytes}`。

    复用 `_zip.py::enumerate_images` 的「倒数第二段 == images」规则，
    兼容 `images/x.jpg` / `{stem}/auto/images/x.jpg` 等多种 backend 输出。
    `sha` = 图片文件名 stem（MinerU 通常用图片内容 sha 命名）。
    """
    mapping: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            parts = name.split("/")
            if len(parts) < 2 or parts[-2] != "images":
                continue
            stem = parts[-1].rsplit(".", 1)[0] if "." in parts[-1] else parts[-1]
            if not stem:
                continue
            with zf.open(info) as f:
                mapping[stem] = f.read()
    return mapping


def sniff_image_mime(blob: bytes) -> str:
    """通过魔数（magic bytes）判断图片 mime，不信任文件名后缀。

    支持 JPEG / PNG / WebP / GIF；未知类型返回 `application/octet-stream`
    （前端 `<img>` 会渲染失败，但不会崩；后端不抛 422 是因为图片本身合法、只是嗅探不到）。
    """
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    if blob[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "application/octet-stream"
