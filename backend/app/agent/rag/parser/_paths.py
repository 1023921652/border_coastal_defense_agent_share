"""路径校验工具：防路径遍历。

`document_id` / `image_sha` 必须满足严格白名单才允许拼路径。
"""
from __future__ import annotations

from pathlib import Path

# MinerU 图片 sha 是文件名 stem，通常是 hex / base32；放宽到 `[A-Za-z0-9_\-]`
_IMAGE_SHA_RE = r"^[A-Za-z0-9_\-]{1,128}$"


def validate_document_id(doc_id: int) -> int:
    """INT64 非负。FastAPI 层建议用 Annotated[int, Path(ge=0, le=2**63-1)]，
    本函数是业务层的二次校验（防止内部调用绕过路由 converter）。"""
    if not isinstance(doc_id, int) or doc_id < 0 or doc_id >= 2**63:
        raise ValueError(f"invalid document_id: {doc_id!r}")
    return doc_id


def validate_image_sha(sha: str) -> str:
    """图片 sha 字符白名单。"""
    import re

    if not isinstance(sha, str) or not re.match(_IMAGE_SHA_RE, sha):
        raise ValueError(f"invalid image_sha: {sha!r}")
    return sha


def safe_resolve(base_dir: Path, doc_id: int, *parts: str) -> Path:
    """拼 base_dir / {doc_id} / *parts，断言 resolve 后仍在 base_dir 子树内。

    防止 `..` 或绝对路径穿越。
    """
    # 返回一个 Path 实例，提供跨平台支持：自动处理不同操作系统的路径分隔符（Windows 的 \ 和 Linux/macOS 的 /），让你可以用统一的 Path 方法操作路径，
    # resolve()如果 base_dir 是相对路径（如 "./data" 或 "../files"），它会基于当前工作目录（Current Working Directory） 拼接，返回完整的绝对路径。
    base = Path(base_dir).resolve()
    target = (base / str(doc_id) / Path(*parts)).resolve()  # type: ignore[arg-type]
    # Path(*parts) 在 parts 为空时返回 "."，安全
    if base != target and base not in target.parents:
        raise ValueError(f"path escapes base_dir: base={base} target={target}")
    return target
