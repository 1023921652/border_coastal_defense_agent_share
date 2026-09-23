"""上传闸门：MIME 白名单 + 大小上限 + 文件名净化。

入口最早处调用（api/v1/mineru_rag.py 接到 UploadFile 后立刻 validate_upload），
避免大文件落盘后再被拒。
"""
from __future__ import annotations

import os
import re

from fastapi import HTTPException

from app.core.config import settings

# 允许的 MIME 类型（python-magic 嗅探结果或客户端声明兜底）
ALLOWED_MIME: set[str] = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# 文件名净化：去路径分隔符、控制字符；保留扩展名
_FILENAME_PURIFY_RE = re.compile(r"[\\/\x00-\x1f]")


def _purify_filename(raw: str) -> str:
    r"""去 basename + 去控制字符 + strip；违例返回空串。

    Windows 下 `\` 也作路径分隔符，故统一先 `os.path.basename`，再正则滤控制字符。
    """
    #  raw or "" —— 防御 raw=None 时 os.path.basename(None) 抛 TypeError。
    #   - os.path.basename —— 把 "a/b/c.pdf"、"C:\\Users\\x\\c.pdf"、"../etc/passwd" 这类带路径分隔符的输入切成最后的文件名段
    base = os.path.basename(raw or "")
    # \\ 和 /   │ basename 之后理论上不会有，但兜底——某些畸形输入（URL 编码、非规范分隔符）可能漏过，再洗一遍                                        │
    #   ├───────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
    #   │ \x00-\x1f │ ASCII 控制字符（NUL、换行 \n、回车 \r、TAB 等）。NUL 在 C 字符串里截断，\n 在日志/HTTP header 里注入换行（HTTP response            │
    #   │           │ splitting、日志投毒）
    pure = _FILENAME_PURIFY_RE.sub("", base).strip()
    # 去掉首尾的点和空格（Windows 下尾点会丢，跨平台一致化）
    pure = pure.strip(". ")
    if len(pure) > 200:
        # 保留扩展名的前提下截断
        stem, dot, ext = pure.rpartition(".")
        if dot and stem:
            pure = stem[: 200 - len(ext) - 1] + "." + ext
        else:
            pure = pure[:200]
    return pure


def validate_upload(*, filename: str, content: bytes, mime: str) -> str:
    """返回净化后的 filename；违例抛 HTTPException。

    - 413：size > settings.mineru_max_upload_bytes
    - 415：mime 不在白名单
    - 400：filename 经净化后为空
    """
    if len(content) > settings.mineru_max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=(
                f"file too large: {len(content)} > "
                f"{settings.mineru_max_upload_bytes}"
            ),
        )
    if mime not in ALLOWED_MIME:
        raise HTTPException(
            status_code=415,
            detail=f"unsupported mime type: {mime!r}; allowed: {sorted(ALLOWED_MIME)}",
        )
    pure = _purify_filename(filename)
    if not pure:
        raise HTTPException(
            status_code=400,
            detail=f"invalid filename after purification: {filename!r}",
        )
    return pure
