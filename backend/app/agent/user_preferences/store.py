"""用户偏好档案存储：per-user markdown 读写。

设计（对齐 deepagents MemoryMiddleware 的「档案注入 system prompt」语义，
但 per-user 动态路径 + 最小依赖自实现）：
- 路径：{root}/enterprise-{eid}/user-{uid}/preferences.md（目录范式照抄
  app/chat/history/file_store.py 的 session_dir）
- 读走 TTL 缓存（model call 热路径每轮都读）；写后主动失效
- 原子写：.tmp + os.replace（防中途崩溃留半个文件）
- 并发：多 pod 文件覆写竞态 = 后写赢（每次全量 merge 覆写，幂等，可接受）；
  进程内 per-user 进行中标志防同用户重复触发总结
- 任何读失败返 ""（偏好是增强非依赖，绝不阻塞聊天主链路）
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Tuple

import aiofiles
import aiofiles.os

from app.core.config import settings
from app.core.time import attach_bj_tz, fmt_bj_iso

logger = logging.getLogger("user_preferences")


class PreferenceStore:
    """偏好 md 档案读写 + TTL 缓存 + per-user 进行中标志。"""

    def __init__(self, root: Path, cache_ttl: float = 60.0) -> None:
        self._root = Path(root)
        self._cache_ttl = max(0.0, float(cache_ttl))
        # (eid, uid) -> (expire_ts, content)
        self._cache: Dict[Tuple[int, int], Tuple[float, str]] = {}
        # 进行中标志：同用户总结互斥（触发点在热路径上，不可 await 等锁）
        self._inflight: set[Tuple[int, int]] = set()

    def _pref_path(self, enterprise_id: int, user_id: int) -> Path:
        return self._root / f"enterprise-{enterprise_id}" / f"user-{user_id}" / "preferences.md"

    async def aload(self, enterprise_id: int, user_id: int) -> str:
        """读偏好档案；不存在 / 读失败返 ""（偏好是增强非依赖）。"""
        key = (enterprise_id, user_id)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]
        path = self._pref_path(enterprise_id, user_id)
        try:
            async with aiofiles.open(path, mode="r", encoding="utf-8") as f:
                content = await f.read()
        except FileNotFoundError:
            content = ""
        except OSError as e:
            # 磁盘/权限问题：返空继续，不让偏好故障波及聊天
            logger.warning("[user-prefs] read failed eid=%s uid=%s: %s",
                           enterprise_id, user_id, e)
            content = ""
        self._cache[key] = (now + self._cache_ttl, content)
        return content

    def load_sync(self, enterprise_id: int, user_id: int) -> str:
        """同步读（wrap_model_call 同步路径兜底；与 aload 共享缓存）。"""
        key = (enterprise_id, user_id)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]
        path = self._pref_path(enterprise_id, user_id)
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            content = ""
        except OSError as e:
            logger.warning("[user-prefs] sync read failed eid=%s uid=%s: %s",
                           enterprise_id, user_id, e)
            content = ""
        self._cache[key] = (now + self._cache_ttl, content)
        return content

    async def asave(self, enterprise_id: int, user_id: int, content: str) -> None:
        """全量覆写偏好档案（原子写）+ 写穿缓存。失败抛 OSError 由 caller WARN。

        写穿（而非失效）：总结落盘后的下一次注入 model call 必缓存命中，
        注入热路径运行期零磁盘读（仅进程重启后首次冷读一次）；asave 失败时
        缓存不动（缓存旧值 = 文件旧值，一致性天然成立）。
        """
        path = self._pref_path(enterprise_id, user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".md.tmp")
        async with aiofiles.open(tmp, mode="w", encoding="utf-8") as f:
            await f.write(content)
        os.replace(tmp, path)
        self._cache[(enterprise_id, user_id)] = (
            time.monotonic() + self._cache_ttl, content,
        )

    def invalidate(self, enterprise_id: int, user_id: int) -> None:
        """主动失效缓存（写后调用，让下一次 model call 拿到新档案）。"""
        self._cache.pop((enterprise_id, user_id), None)

    async def amtime(self, enterprise_id: int, user_id: int) -> str | None:
        """读档案 mtime（'YYYY-MM-DD HH:MM:SS+08:00'）；无档案/失败返 None。

        GET 响应用展示「上次更新」；文件级时间戳天然反映手动 PUT 与后台
        自动总结两次写入，无需额外交互。
        """
        try:
            mtime = await aiofiles.os.path.getmtime(self._pref_path(enterprise_id, user_id))
            return fmt_bj_iso(attach_bj_tz(datetime.fromtimestamp(mtime)))
        except OSError:
            return None

    def try_acquire(self, enterprise_id: int, user_id: int) -> bool:
        """占用 per-user 总结标志；已占用返 False（本次跳过，下次水位再触发）。"""
        key = (enterprise_id, user_id)
        if key in self._inflight:
            return False
        self._inflight.add(key)
        return True

    def release(self, enterprise_id: int, user_id: int) -> None:
        """释放进行中标志（finally 必调）。"""
        self._inflight.discard((enterprise_id, user_id))


_store: PreferenceStore | None = None


def get_preference_store() -> PreferenceStore:
    """模块级单例（对齐 llm/__init__ 懒加载范式；测试可直接构造新实例）。"""
    global _store
    if _store is None:
        _store = PreferenceStore(
            root=Path(settings.user_prefs_root),
            cache_ttl=settings.user_prefs_cache_ttl_sec,
        )
    return _store
