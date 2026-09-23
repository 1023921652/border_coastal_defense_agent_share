"""ZIP 解压辅助：MinerU `/file_parse` 响应 body 是 application/zip。

ZIP 内通常包含：
- `{stem}_content_list.json`：切分后的 content_list（block 数组）
- `{stem}_model.json` / `{stem}_origin.pdf` / `{stem}_layout.pdf`：模型/调试输出
- `images/`：图片目录（文件名是 sha）

用 glob 取 content_list，不硬编码文件名 stem。
"""
from __future__ import annotations

import io
import json
import logging
import zipfile

from pydantic import ValidationError

from app.agent.rag.parser.models import ContentBlock

logger = logging.getLogger(__name__)


def _open_zip(zip_bytes: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(zip_bytes))


def extract_content_list(zip_bytes: bytes) -> list[ContentBlock]:
    """从 ZIP 中找 `*_content_list.json` 并解析。

    多个匹配时取第一个（MinerU 一般只产一个）；无匹配抛 ValueError。

    单块校验失败（如 MinerU 新版本字段类型变化产生的脏块）只 WARN + 跳过该块，
    不让一块脏数据毁掉整篇文档解析（RAG 容错优先）。
    """
    with _open_zip(zip_bytes) as zf:
        names = zf.namelist()
        candidates = [n for n in names if n.endswith("_content_list.json")]
        if not candidates:
            raise ValueError(
                f"no *_content_list.json in mineru zip; files={names[:5]}..."
            )
        if len(candidates) > 1:
            logger.warning(
                "multiple content_list found in zip: %s; using first", candidates
            )
        with zf.open(candidates[0]) as f:
            data = json.loads(f.read().decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError(
            f"content_list root is not a list: got {type(data).__name__}"
        )
    blocks: list[ContentBlock] = []
    for i, raw in enumerate(data):
        try:
            blocks.append(ContentBlock.model_validate(raw))
        except ValidationError:
            logger.warning(
                "skip malformed content_list block at index %d: %.200r", i, raw
            )
    return blocks


def enumerate_images(zip_bytes: bytes) -> dict[str, bytes]:
    """枚举 ZIP 内 images/ 目录所有图片，返回 {sha: bytes}。

    `sha` 取文件名 stem（MinerU 自己生成，通常是图片内容 sha）。
    同名文件在 ZIP 内天然唯一，所以返回的 dict 已经去重。

    路径布局兼容多种 MinerU backend 输出：
    - `images/{sha}.jpg`（pipeline 旧版 / 某些 backend）
    - `{stem}/auto/images/{sha}.jpg`（pipeline 新版，stem=文档名）
    - `{stem}/vlm/images/{sha}.jpg`（vlm backend，未来支持）

    策略：路径按 `/` 切分，倒数第二段是 `images` 就认为是图片文件。
    """
    mapping: dict[str, bytes] = {}
    with _open_zip(zip_bytes) as zf:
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


def sha_from_image_path(img_path: str | None) -> str | None:
    """MinerU image block 的 `img_path` 形如 `images/abc123.jpg`，提取 stem 作为 sha。

    None / 空串 / 无法解析返回 None（adapter 会跳过）。
    """
    if not img_path:
        return None
    name = img_path.replace("\\", "/").rsplit("/", 1)[-1]
    if not name or "." not in name:
        return name or None
    return name.rsplit(".", 1)[0]
