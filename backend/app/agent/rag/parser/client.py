"""httpx 异步客户端：调 MinerU `/file_parse`，返回 ZIP 字节。

v9 鲁棒性：
- 分类超时（connect 短 / read 长）
- 指数退避重试（仅网络错误 / 5xx；4xx 直接放弃）
- 慢调用（> 60s）WARNING 日志
- 复用全局 httpx.AsyncClient（保活）

httpx.AsyncClient 生命周期：模块级单例 + FastAPI lifespan 管理关闭。
"""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from app.core.config import settings
from app.notifications.ops_alert import areport_service_error

logger = logging.getLogger(__name__)

# 慢调用阈值（秒）：超过打 WARNING，帮发现退化
_SLOW_CALL_THRESHOLD_SEC = 60.0

# 模块级 httpx.AsyncClient 单例（首次 await acall_mineru 时懒加载）
_client: httpx.AsyncClient | None = None
_client_lock = asyncio.Lock()


async def get_mineru_client() -> httpx.AsyncClient:
    """模块级 httpx.AsyncClient 单例。

    单例理由：HTTP/2 连接复用、DNS 缓存、限流底层共享。
    event loop 绑定：与 AsyncMilvusClient 单例同性质，测试换 loop 时需 reset。
    """
    global _client
    if _client is not None and not _client.is_closed:
        return _client
    async with _client_lock:
        if _client is None or _client.is_closed:
            logger.info("creating httpx.AsyncClient for mineru: %s", settings.mineru_base_url)
            _client = httpx.AsyncClient(
                base_url=settings.mineru_base_url,
                timeout=httpx.Timeout(
                    connect=settings.mineru_connect_timeout_sec,
                    read=settings.mineru_request_timeout_sec,
                    write=settings.mineru_connect_timeout_sec,
                    pool=settings.mineru_connect_timeout_sec,
                ),
                headers={"Accept": "application/zip"},
            )
    return _client


async def close_mineru_client() -> None:
    """FastAPI lifespan 关闭时调用；幂等。"""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def _build_form(
    file_bytes: bytes, filename: str
) -> tuple[dict[str, tuple[str, bytes]], dict[str, str | list[str]]]:
    """构造 multipart 字段：files（dict 形式）+ data（dict 形式）。

    MinerU `/file_parse` schema 关键点：
    - 字段名是 `files`（复数，数组），不是 `file`
    - 字段名是 `lang_list`（数组），不是 `language`
    - `data` 必须是 Mapping（dict），否则 httpx 会走 compat 分支把 list[tuple] 当 raw content，
      生成 SyncByteStream，在 AsyncClient 上发请求会抛
      "Attempted to send an sync request with an AsyncClient instance."
    - `lang_list` 用 list[str] 触发 MultipartStream 展开为多个同名 part，
      匹配 FastAPI 的 `list[str]` schema。
    """
    lang = settings.mineru_lang_list_csv or "ch"
    files = {"files": (filename, file_bytes)}
    data: dict[str, str | list[str]] = {
        "backend": settings.mineru_backend,
        # 指定文档语言。帮助OCR引擎更准确地识别文字，需与文档实际语言匹配
        "lang_list": [lang],
        "return_content_list": "true",
        "return_images": "true",
        # 以ZIP压缩包形式返回结果。开启后，API返回一个包含所有解析结果文件（如Markdown、JSON、图片等）的ZIP压缩包。
        "response_format_zip": "true",
    }
    return files, data


def _should_retry(exc: Exception, status: int | None) -> bool:
    """重试策略：仅网络错误 / 5xx / 429；4xx 直接放弃。"""
    if isinstance(exc, (httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout)):
        return True
    if status is not None and (status >= 500 or status == 429):
        return True
    return False


async def call_mineru(
    *,
    file_bytes: bytes,
    filename: str,
) -> bytes:
    """调 MinerU /file_parse，返回 ZIP 字节。

    指数退避：initial=settings.mineru_backoff_initial_sec，最多 max_retries 次。
    最终失败抛 httpx.HTTPStatusError / httpx.HTTPError 给上层。

    慢调用日志：> 60s 打 WARNING + filename + size + 耗时。
    """
    client = await get_mineru_client()
    files, data = _build_form(file_bytes, filename)
    last_exc: Exception | None = None

    for attempt in range(settings.mineru_max_retries + 1):
        start = time.perf_counter()
        status: int | None = None
        try:
            # 当你同时使用 files=files 和 data=data 时，httpx 会自动将请求的 Content-Type 设置为 multipart/form-data（文件上传专用格式）。此时：
            # files 中的文件会被编码为多个“文件部分”（Part）。
            # data 中的键值对会被编码为“文本字段部分”（Part）。
            # 这两者共同组成了完整的 HTTP 请求体（Body）。
            resp = await client.post("/file_parse", files=files, data=data)
            status = resp.status_code
            if status == 422:
                # FastAPI 校验失败：把响应体带进日志，便于排查字段名错误
                logger.error(
                    "mineru 422 validation error: file=%r body=%s",
                    filename, resp.text[:1000],
                )
            resp.raise_for_status()
            elapsed = time.perf_counter() - start
            if elapsed > _SLOW_CALL_THRESHOLD_SEC:
                logger.warning(
                    "mineru slow call: file=%r size=%d elapsed=%.2fs attempt=%d",
                    filename, len(file_bytes), elapsed, attempt,
                )
            else:
                logger.info(
                    "mineru call ok: file=%r size=%d elapsed=%.2fs attempt=%d",
                    filename, len(file_bytes), elapsed, attempt,
                )
            return resp.content
        except httpx.HTTPStatusError as e:
            last_exc = e
            status = e.response.status_code if e.response is not None else None
            if not _should_retry(e, status) or attempt >= settings.mineru_max_retries:
                logger.error(
                    "mineru call failed (no retry): file=%r status=%s attempt=%d err=%s",
                    filename, status, attempt, e,
                )
                # 运维通知：仅服务端故障（5xx / 429 / 状态不可知）上报；
                # 4xx / 422 是客户端文件问题，不属服务异常
                if status is None or status >= 500 or status == 429:
                    await areport_service_error("mineru", "file_parse", e)
                raise
            logger.warning(
                "mineru call status=%s (will retry %d/%d): file=%r",
                status, attempt + 1, settings.mineru_max_retries, filename,
            )
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout, httpx.HTTPError) as e:
            last_exc = e
            if attempt >= settings.mineru_max_retries:
                logger.error(
                    "mineru call network error (no retry left): file=%r attempt=%d err=%s",
                    filename, attempt, e,
                )
                # 网络错终态 = MinerU 服务不可达 / 超时，无条件上报运维通知
                await areport_service_error("mineru", "file_parse", e)
                raise
            logger.warning(
                "mineru network error (will retry %d/%d): file=%r err=%s",
                attempt + 1, settings.mineru_max_retries, filename, e,
            )

        # 指数退避：2s / 4s / 8s...
        backoff = settings.mineru_backoff_initial_sec * (2 ** attempt)
        await asyncio.sleep(backoff)

    # 理论不可达（循环内必 return 或 raise）；保险兜底
    raise last_exc  # type: ignore[misc]
