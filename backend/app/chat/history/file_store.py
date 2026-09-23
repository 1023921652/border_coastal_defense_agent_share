"""文件 IO（messages.jsonl / manifest.json）+ 熔断器。

设计：
- 每会话单目录：enterprise-{eid}/user-{uid}/{thread_id}/
- messages.jsonl 流式追加（aiofiles async append）
- manifest.json 覆盖写（PATCH 元数据时同步）
- _FileCircuitBreaker：连续失败 N 次开路 60s，期间跳过文件写入
  （半开试探 + 成功后清零；仅内存，单进程）
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import aiofiles

from app.core.config import settings
from app.chat.history.exceptions import CircuitOpenError

logger = logging.getLogger(__name__)


# thread_id 字符集白名单：字母数字 + 下划线 + 短横线 + 等号；长度 1-128
# 含 `=` 是为了兼容现有 thread_id 形如 "user_id=fp-abc123" 的历史数据
# （见 app/api/v1/chat.py::_resolve_thread_id）；拒绝 / \ .. : \x00 \n 控制字符
# 防 path traversal 与 Windows 保留字符
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_\-=]{1,128}$")


# ============ 路径构造 ============
def _root() -> Path:
    """根目录（每次读 settings，便于运行期覆盖；常见 case 走缓存即可）。"""
    return Path(settings.chat_history_root)


def session_dir(enterprise_id: int, user_id: int, thread_id: str) -> Path:
    """构造单会话目录路径。

    传入参数已由 caller 校验（eid>0 / uid>0 / thread_id 非空且无路径分隔符）。
    """
    return _root() / f"enterprise-{enterprise_id}" / f"user-{user_id}" / thread_id


def messages_jsonl_path(enterprise_id: int, user_id: int, thread_id: str) -> Path:
    return session_dir(enterprise_id, user_id, thread_id) / "messages.jsonl"


def manifest_path(enterprise_id: int, user_id: int, thread_id: str) -> Path:
    return session_dir(enterprise_id, user_id, thread_id) / "manifest.json"


def _validate_thread_id(thread_id: str) -> None:
    """防 path traversal + Windows 保留字符：白名单校验。

    旧实现仅黑名单 `..` / `/` / `\\`，未防 `:` `\x00` `\n` 等控制字符与 Windows
    保留字符；改白名单 `^[A-Za-z0-9_\\-=]{1,128}$` 双重防御。
    含 `=` 兼容现有 "user_id=..." 形态的 thread_id。
    """
    if not isinstance(thread_id, str) or not _THREAD_ID_RE.match(thread_id):
        raise ValueError(f"invalid thread_id: {thread_id!r}")


# ============ 熔断器 ============
class _FileCircuitBreaker:
    """文件 IO 熔断器（单进程；多 pod 需共享卷 + 分布式锁，本期不实现）。

    状态机：
    - CLOSED：正常通过，记录失败次数；连续 N 次失败 → OPEN
    - OPEN：拒绝所有请求 60s；过期 → HALF_OPEN
    - HALF_OPEN：放一个请求试探；成功 → CLOSED；失败 → OPEN

    线程安全：asyncio.Lock 保护状态变更。
    """

    def __init__(
        self,
        threshold: int | None = None,
        ttl_sec: int | None = None,
    ) -> None:
        self._threshold = threshold or settings.chat_history_file_cb_threshold
        self._ttl_sec = ttl_sec or settings.chat_history_file_cb_ttl_sec
        self._failures = 0
        self._opened_at: float | None = None
        self._state = "closed"                    # closed | open | half_open
        self._lock = asyncio.Lock()

    @property
    def state(self) -> str:
        return self._state

    async def acquire(self) -> None:
        """调用前判断：OPEN → 抛 CircuitOpenError；HALF_OPEN/CLOSED → 放行。"""
        async with self._lock:
            if self._state == "open":
                # 检查是否到期转 HALF_OPEN
                now = _now_ts()
                if self._opened_at is not None and (now - self._opened_at) >= self._ttl_sec:
                    self._state = "half_open"
                    logger.info("file circuit breaker → half_open")
                else:
                    raise CircuitOpenError(
                        f"file circuit open (failures={self._failures}, "
                        f"opened_at={self._opened_at})"
                    )

    async def record_success(self) -> None:
        async with self._lock:
            if self._state != "closed":
                logger.info(
                    "file circuit breaker → closed (recovered after %d failures)",
                    self._failures,
                )
            self._failures = 0
            self._opened_at = None
            self._state = "closed"
        from app.chat.history.metrics import set_circuit_state
        set_circuit_state("closed")

    async def record_failure(self) -> None:
        async with self._lock:
            self._failures += 1
            if self._state == "half_open" or self._failures >= self._threshold:
                self._state = "open"
                self._opened_at = _now_ts()
                logger.warning(
                    "file circuit breaker → open (failures=%d)", self._failures,
                )
        from app.chat.history.metrics import set_circuit_state
        set_circuit_state("open")


def _now_ts() -> float:
    """单测可 patch 的时间获取。"""
    import time
    return time.monotonic()


# 模块级单例
_cb = _FileCircuitBreaker()


def reset_circuit_breaker() -> None:
    """测试用：重置熔断器状态。"""
    _cb._failures = 0
    _cb._opened_at = None
    _cb._state = "closed"


# ============ 文件操作 ============
async def aappend_message_jsonl(
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    message: dict[str, Any],
) -> None:
    """追加单条消息到 messages.jsonl。

    失败策略：
    - 熔断开启 → 抛 CircuitOpenError（caller 决定降级）
    - 单次 IO 失败 → 计入熔断器；抛原异常（caller WARN）
    """
    if not settings.chat_history_file_enabled:
        return

    _validate_thread_id(thread_id)
    await _cb.acquire()                          # OPEN 抛 CircuitOpenError

    path = messages_jsonl_path(enterprise_id, user_id, thread_id)
    line = json.dumps(_to_jsonable(message), ensure_ascii=False) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(path, mode="a", encoding="utf-8") as f:
            await f.write(line)
        await _cb.record_success()
    except Exception as e:
        await _cb.record_failure()
        raise


async def awrite_manifest(
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    manifest: dict[str, Any],
) -> None:
    """覆盖写 manifest.json（PATCH 会话元数据时同步）。

    失败策略同 aappend_message_jsonl。
    """
    if not settings.chat_history_file_enabled:
        return

    _validate_thread_id(thread_id)
    await _cb.acquire()

    path = manifest_path(enterprise_id, user_id, thread_id)
    payload = json.dumps(_to_jsonable(manifest), ensure_ascii=False, indent=2)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 先写 .tmp 再 rename，原子替换（防中途崩溃留下半个文件）
        tmp = path.with_suffix(".json.tmp")
        async with aiofiles.open(tmp, mode="w", encoding="utf-8") as f:
            await f.write(payload)
        os.replace(tmp, path)
        await _cb.record_success()
    except Exception as e:
        await _cb.record_failure()
        raise


async def aread_messages_jsonl(
    enterprise_id: int,
    user_id: int,
    thread_id: str,
) -> list[dict[str, Any]]:
    """读 messages.jsonl 全量（用于从文件恢复 / 调试）。

    文件不存在返空列表。
    """
    path = messages_jsonl_path(enterprise_id, user_id, thread_id)
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    async with aiofiles.open(path, mode="r", encoding="utf-8") as f:
        async for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                logger.warning("invalid jsonl line in %s, skip", path)
    return out


async def aremove_messages_from_jsonl(
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    uuids: set[str],
) -> int:
    """从 messages.jsonl 移除指定 message_uuid 的行（用户主动删除消息）。

    jsonl 平时仅 append，删除需读全量 → 过滤 → .tmp + os.replace 原子重写。
    返回实际移除的行数（uuid 未命中 / 文件不存在返 0，幂等）。
    失败策略同 aappend_message_jsonl（熔断器 + 抛原异常由 caller WARN）。
    """
    if not uuids:
        return 0
    if not settings.chat_history_file_enabled:
        return 0

    _validate_thread_id(thread_id)
    await _cb.acquire()

    path = messages_jsonl_path(enterprise_id, user_id, thread_id)
    if not path.exists():
        return 0
    try:
        kept_lines: list[str] = []
        removed = 0
        async with aiofiles.open(path, mode="r", encoding="utf-8") as f:
            async for line in f:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError:
                    logger.warning("invalid jsonl line in %s, drop on rewrite", path)
                    continue  # 重写窗口顺带丢弃坏行（与 aread 容忍策略一致）
                if obj.get("message_uuid") in uuids:
                    removed += 1
                else:
                    kept_lines.append(stripped)
        tmp = path.with_suffix(".jsonl.tmp")
        async with aiofiles.open(tmp, mode="w", encoding="utf-8") as f:
            for kept in kept_lines:
                await f.write(kept + "\n")
        os.replace(tmp, path)
        await _cb.record_success()
        return removed
    except Exception as e:
        await _cb.record_failure()
        raise


async def aremove_session_dir(
    enterprise_id: int,
    user_id: int,
    thread_id: str,
) -> int:
    """递归删 thread 目录；返删掉的 jsonl 行数（不抛错，文件不存在返 0）。

    用于 DELETE /sessions/{thread_id}。
    """
    _validate_thread_id(thread_id)
    path = session_dir(enterprise_id, user_id, thread_id)
    if not path.exists():
        return 0

    # 统计 messages.jsonl 行数（用于响应 message_count）
    count = 0
    jsonl = path / "messages.jsonl"
    if jsonl.exists():
        try:
            async with aiofiles.open(jsonl, mode="r", encoding="utf-8") as f:
                async for line in f:
                    if line.strip():
                        count += 1
        except Exception as e:
            logger.warning("count jsonl lines failed %s: %s", jsonl, e)

    try:
        shutil.rmtree(path)
    except Exception as e:
        logger.warning("rmtree %s failed: %s", path, e)

    return count


# ============ 工具 ============
def _to_jsonable(obj: Any) -> Any:
    """datetime / Path / set 等转 jsonable。"""
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, set):
        return list(obj)
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_jsonable(v) for v in obj]
    return obj
