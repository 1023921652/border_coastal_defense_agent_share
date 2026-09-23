"""资产文件存储抽象（Phase 2）。

设计：
- StorageBackend：ABC，定义 put/get/delete/stat 四个协程接口
- LocalBackend：本地文件系统实现（默认；原子写 + Range 支持）
- S3Backend：stub（prod 接入 MinIO/OSS/S3 时填实）

路径约定（LocalBackend）：
    {root}/enterprise-{eid}/user-{uid}/assets/{ab}/{asset_id}
    其中 ab = sha256[:2]，做分桶避免单目录百万文件

并发安全：
- put 用 .tmp + os.replace 原子替换；同 key 并发写最终一致
- get 在 Windows 上要求文件已存在（部分读 race 由 caller 重试）

Range 支持：
- bytes=start-end / bytes=start- / bytes=-suffix 三种格式
- 不满足时 caller 返 416
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import aiofiles

from app.core.config import settings

logger = logging.getLogger(__name__)


# ============ Range 解析 ============
@dataclass(frozen=True)
class RangeInfo:
    """HTTP Range 解析结果。

    三种形态：
    - bytes=0-99    → start=0, end=99, total=N（前 100 字节）
    - bytes=100-    → start=100, end=N-1, total=N（从 100 到末尾）
    - bytes=-100    → start=N-100, end=N-1, total=N（末尾 100 字节）
    """
    start: int
    end: int
    total: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1


_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range_header(range_header: str, total: int) -> Optional[RangeInfo]:
    """解析 Range 头。

    返 None=非法格式（caller 应抛 416）；有效则返 RangeInfo。
    """
    m = _RANGE_RE.match(range_header.strip())
    if not m:
        return None
    s, e = m.group(1), m.group(2)
    if not s and not e:
        return None
    if not s:
        # bytes=-suffix：末尾 N 字节
        suffix = int(e)
        if suffix <= 0 or suffix > total:
            return None
        start = total - suffix
        end = total - 1
    elif not e:
        # bytes=start-：从 start 到末尾
        start = int(s)
        if start >= total:
            return None
        end = total - 1
    else:
        start = int(s)
        end = int(e)
        if start > end or start >= total:
            return None
        end = min(end, total - 1)  # end 超过 total 时 clamp
    return RangeInfo(start=start, end=end, total=total)


# ============ Stat 结果 ============
@dataclass(frozen=True)
class AssetStat:
    """资产文件元信息（不读内容）。"""
    key: str
    size: int
    mtime: float
    exists: bool


# ============ StorageBackend 抽象 ============
class StorageBackend(ABC):
    """存储后端抽象。

    所有方法都是 async；同步语义由 caller 用 asyncio.to_thread 包裹。
    key 是相对路径（不含 root），由 caller 拼好传入。
    """

    @abstractmethod
    async def put(self, key: str, data: bytes) -> None:
        """覆盖写整个文件（原子）。失败抛 StorageError。"""

    @abstractmethod
    async def get(
        self, key: str, range_header: Optional[str] = None,
    ) -> tuple[bytes, Optional[RangeInfo]]:
        """读文件（可带 Range）。

        返 (data, range_info)；range_info=None 表示全文。
        key 不存在抛 FileNotFoundError；其他 IO 抛 StorageError。
        """

    @abstractmethod
    async def delete(self, key: str) -> bool:
        """删文件。返 True=已删 / False=key 不存在。"""

    @abstractmethod
    async def stat(self, key: str) -> AssetStat:
        """查元信息（不读内容）。exists=False 表示不存在。"""


# ============ LocalBackend ============
class LocalBackend(StorageBackend):
    """本地文件系统实现。

    适合：单 pod / 多 pod 共享 PV（NFS / cephfs）；prod 大规模建议切 S3Backend。
    """

    def __init__(self, root: Optional[str] = None) -> None:
        self._root = Path(root or settings.chat_assets_root).resolve()
        # 模块加载时不创建根目录（延迟到首次 put），避免 dev 模式启动报错
        logger.debug("LocalBackend root=%s", self._root)

    def _full_path(self, key: str) -> Path:
        """key → 完整路径；同时校验 path traversal。"""
        # key 必须是相对路径，不能含 .. 或绝对路径
        if not key or ".." in key.split("/") or key.startswith("/"):
            raise ValueError(f"invalid key: {key!r}")
        full = (self._root / key).resolve()
        # resolve 后必须仍在 root 下（防 symlink 逃逸）
        try:
            full.relative_to(self._root)
        except ValueError as e:
            raise ValueError(f"key escapes root: {key!r}") from e
        return full

    async def put(self, key: str, data: bytes) -> None:
        full = self._full_path(key)
        full.parent.mkdir(parents=True, exist_ok=True)
        # 写 .tmp 再 rename，原子替换（防中途崩溃留半个文件）
        # 用 NamedTemporaryFile 保 Windows 兼容（delete=False + manual remove）
        try:
            # 注意：tempfile 同步 API；aiofiles 没提供 NamedTemporaryFile
            # 用 to_thread 包裹避免阻塞 event loop（写 10MB 大约 50ms，可接受）
            await _atomic_write_async(full, data)
        except OSError as e:
            logger.warning("LocalBackend.put failed key=%s: %s", key, e)
            from app.chat.history.exceptions import StorageError
            raise StorageError(f"put failed: {key}", cause=e) from e

    async def get(
        self, key: str, range_header: Optional[str] = None,
    ) -> tuple[bytes, Optional[RangeInfo]]:
        full = self._full_path(key)
        if not full.exists():
            raise FileNotFoundError(f"asset not found: {key}")
        try:
            if range_header:
                # 先取 total
                total = full.stat().st_size
                ri = parse_range_header(range_header, total)
                if ri is None:
                    # 让 caller 抛 416
                    raise ValueError("invalid range")
                async with aiofiles.open(full, mode="rb") as f:
                    await f.seek(ri.start)
                    data = await f.read(ri.length)
                return data, ri
            else:
                async with aiofiles.open(full, mode="rb") as f:
                    data = await f.read()
                return data, None
        except OSError as e:
            logger.warning("LocalBackend.get failed key=%s: %s", key, e)
            from app.chat.history.exceptions import StorageError
            raise StorageError(f"get failed: {key}", cause=e) from e

    async def delete(self, key: str) -> bool:
        full = self._full_path(key)
        if not full.exists():
            return False
        try:
            full.unlink()
            # 顺手清空目录（桶目录与 user 目录；保留 root/enterprise/user 三级）
            # 不抛错：rmdir 在非空目录上 fail 是预期行为
            for parent in [full.parent, full.parent.parent]:
                try:
                    parent.rmdir()
                except OSError:
                    break
            return True
        except OSError as e:
            logger.warning("LocalBackend.delete failed key=%s: %s", key, e)
            from app.chat.history.exceptions import StorageError
            raise StorageError(f"delete failed: {key}", cause=e) from e

    async def stat(self, key: str) -> AssetStat:
        full = self._full_path(key)
        if not full.exists():
            return AssetStat(key=key, size=0, mtime=0.0, exists=False)
        st = full.stat()
        return AssetStat(
            key=key, size=st.st_size, mtime=st.st_mtime, exists=True,
        )


async def _atomic_write_async(path: Path, data: bytes) -> None:
    """原子写：先写 .tmp 再 os.replace。

    用 aiofiles 写 + asyncio.to_thread 跑 os.replace（同步 syscall，瞬时完成）。
    """
    tmp_fd, tmp_path = tempfile.mkstemp(
        prefix=".tmp_",
        suffix=path.suffix or ".bin",
        dir=str(path.parent),
    )
    tmp = Path(tmp_path)
    # 关闭 fd，让 aiofiles 重新打开（避免 Windows 上 fd 占用）
    os.close(tmp_fd)
    try:
        async with aiofiles.open(tmp, mode="wb") as f:
            await f.write(data)
            await f.flush()
            # Windows 上 fsync 是必须的，否则 os.replace 偶尔能读到旧数据
            os.fsync(f.fileno())
        # os.replace 是原子 syscall（POSIX rename / Windows ReplaceFile）
        import asyncio
        await asyncio.to_thread(os.replace, str(tmp), str(path))
    except Exception:
        # 清理 .tmp（best effort）
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ============ S3Backend stub（prod 用，本期不实现）============
class S3Backend(StorageBackend):
    """S3-compatible 对象存储后端（stub）。

    接入 MinIO / 阿里 OSS / AWS S3 时填实。
    关键差异点：
    - put：multipart upload（>5MB 自动分片）
    - get：原生 Range 支持（GetObject 的 range 参数）
    - delete：批量 DeleteObjects
    - stat：HeadObject
    本期留 stub，所有方法 raise NotImplementedError。
    """

    def __init__(self, endpoint_url: str, bucket: str, access_key: str,
                 secret_key: str) -> None:
        self._endpoint = endpoint_url
        self._bucket = bucket
        self._ak = access_key
        self._sk = secret_key
        logger.warning(
            "S3Backend is a stub; configure a real client before production use"
        )

    async def put(self, key: str, data: bytes) -> None:
        raise NotImplementedError("S3Backend.put not implemented")

    async def get(
        self, key: str, range_header: Optional[str] = None,
    ) -> tuple[bytes, Optional[RangeInfo]]:
        raise NotImplementedError("S3Backend.get not implemented")

    async def delete(self, key: str) -> bool:
        raise NotImplementedError("S3Backend.delete not implemented")

    async def stat(self, key: str) -> AssetStat:
        raise NotImplementedError("S3Backend.stat not implemented")


# ============ 工厂 + 单例 ============
_backend: Optional[StorageBackend] = None


def get_storage_backend() -> StorageBackend:
    """返回全局 StorageBackend 单例。

    默认 LocalBackend；prod 切 S3 时改这里（或加 settings.chat_assets_backend 字段）。
    单例避免每次请求重新 open root。
    """
    global _backend
    if _backend is None:
        # 本期只支持 local；S3 接入后从这里分支
        _backend = LocalBackend()
    return _backend


def reset_storage_backend_for_test() -> None:
    """测试用：重置单例（方便 monkeypatch）。"""
    global _backend
    _backend = None


# ============ key 工具 ============
def build_asset_key(
    enterprise_id: int, user_id: int, sha256: str, asset_id: str,
) -> str:
    """构造 LocalBackend 使用的相对 key。

    格式：enterprise-{eid}/user-{uid}/assets/{ab}/{asset_id}
        其中 ab = sha256[:2]（分桶）
    """
    ab = sha256[:2]
    return (
        f"enterprise-{enterprise_id}/user-{user_id}/assets/{ab}/{asset_id}"
    )
