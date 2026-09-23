"""资产核心业务（Phase 2）。

入口：
- aupload_asset：multipart 上传（size + magic + sha + EXIF + 缩略图 + 配额 + DB）
- aget_asset：GET（FOR UPDATE SKIP LOCKED + LRU touch + Range 透传）
- adelete_asset：DELETE（owner 校验 + ref_count-1 + 0 时删文件）
- adelete_orphan_assets：GC（24h 未绑 message_uuid）
- aevict_lru_assets：GC（按 last_access_at 淘汰到配额内）

关键约定：
- magic bytes 嗅探真实 mime，不信任 declared_mime（防绕过）
- EXIF 强制剥离（Pillow ImageOps.exif_transpose；军事项目 GPS 绝不能保留）
- sha256 去重：同 enterprise 内同 sha 复用一行（ref_count 累加，不增配额占用）
- 缩略图同步生成（200x200 + 800x800），递归调内部存（thumb_*_url 复用同表）
- 文件写入用 LocalBackend.put 原子替换
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.chat.history.exceptions import (
    AssetNotFoundError,
    AssetValidationError,
    QuotaExceededError,
    StorageError,
)
from app.chat.history import metrics as asset_metrics
from app.chat.history import repository as asset_repo
from app.chat.history.models import ChatAsset
from app.chat.history.quota import acheck_quota
from app.chat.history.storage import (
    AssetStat,
    LocalBackend,
    RangeInfo,
    build_asset_key,
    get_storage_backend,
)
from app.core.config import settings

logger = logging.getLogger(__name__)


# ============ DTO ============
@dataclass(frozen=True)
class AssetUploadResult:
    """上传返回（routes 层翻译为 JSON）。"""
    asset_id: str
    sha256: str
    mime: str
    size_bytes: int
    width: Optional[int]
    height: Optional[int]
    duration_ms: Optional[int]
    thumb_small_id: Optional[str]
    thumb_large_id: Optional[str]
    dedup_hit: bool                          # True=同 sha 已存，ref_count+=1


@dataclass(frozen=True)
class AssetContent:
    """下载返回。"""
    data: bytes
    range_info: Optional[RangeInfo]
    mime: str
    size_bytes: int
    etag: str                                # sha256[:16]


# ============ 公共入口 ============
async def aupload_asset(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    content: bytes,
    declared_mime: str,
    client_sha: Optional[str] = None,
) -> AssetUploadResult:
    """上传单个资产（含缩略图生成 + 去重 + 配额 + DB）。

    失败抛 AssetValidationError / QuotaExceededError / StorageError。
    """
    t0 = time.monotonic()
    size = len(content)
    # 1. size check
    if size <= 0:
        raise AssetValidationError("empty file")
    if size > settings.chat_asset_max_size_bytes:
        raise AssetValidationError(
            f"file too large: {size} > {settings.chat_asset_max_size_bytes}"
        )

    # 2. magic bytes 嗅探真实 mime
    real_mime = _sniff_mime(content)
    if real_mime not in settings.chat_asset_allowed_mimes:
        raise AssetValidationError(
            f"mime not allowed: {real_mime} (declared={declared_mime})"
        )

    # 3. sha256
    sha256 = hashlib.sha256(content).hexdigest()
    if client_sha:
        if client_sha.lower() != sha256:
            raise AssetValidationError(
                f"sha mismatch: client={client_sha[:16]}... actual={sha256[:16]}..."
            )

    # 4. EXIF 剥离 + Pillow 解析宽高/时长
    try:
        clean_content, width, height, duration_ms = _strip_exif_and_parse(
            content, real_mime,
        )
    except Exception as e:
        # Pillow 解析失败 → 拒收（防坏图入库）
        raise AssetValidationError(f"image parse failed: {e}") from e

    # 5. SELECT 现有 asset（同 sha 命中 → ref_count+=1 返同 id，不增配额）
    existing = await asset_repo.afetch_asset_by_sha(
        enterprise_id=enterprise_id, sha256=sha256,
    )
    if existing is not None:
        ok = await asset_repo.aincrement_asset_ref(
            enterprise_id=enterprise_id, asset_id=existing.id,
        )
        if not ok:
            # 极小概率：刚 SELECT 到，对方已删（race）
            # 走 INSERT 路径重新建
            logger.warning(
                "asset race: sha=%s existed but ref inc failed; re-insert",
                sha256[:16],
            )
        else:
            asset_metrics.record_upload(
                bytes_in=size, duration=time.monotonic() - t0,
                mime=real_mime, dedup=True,
            )
            return AssetUploadResult(
                asset_id=existing.id, sha256=sha256, mime=real_mime,
                size_bytes=existing.size_bytes, width=existing.width,
                height=existing.height, duration_ms=existing.duration_ms,
                thumb_small_id=existing.thumb_small,
                thumb_large_id=existing.thumb_large,
                dedup_hit=True,
            )

    # 6. 配额检查（仅未命中去重时）
    # 注意：用 async_session_factory 起一个独立 session 做 quota check
    from app.db.mysql.session import async_session_factory
    async with async_session_factory() as qs:
        async with qs.begin():
            await acheck_quota(
                qs, enterprise_id, user_id, add_bytes=len(clean_content),
            )

    # 7. 写主文件（先写文件，再写 DB；失败时 best-effort 清理）
    backend = get_storage_backend()
    asset_id = secrets.token_urlsafe(22)
    main_key = build_asset_key(enterprise_id, user_id, sha256, asset_id)
    try:
        await backend.put(main_key, clean_content)
    except StorageError:
        # 写失败前没有 DB 行，无需清理
        asset_metrics.record_upload(
            bytes_in=size, duration=time.monotonic() - t0,
            mime=real_mime, dedup=False, error="storage_put",
        )
        raise

    # 8. 同步生成缩略图（独立 ChatAsset 行；message_uuid 用占位符防 orphan GC）
    thumb_small_id: Optional[str] = None
    thumb_large_id: Optional[str] = None
    try:
        thumb_small_id = await _agenerate_and_insert_thumb(
            enterprise_id=enterprise_id, user_id=user_id,
            thread_id=thread_id, parent_asset_id=asset_id,
            content=clean_content, mime=real_mime,
            target_size=settings.chat_asset_thumb_small,
            quality=settings.chat_asset_thumb_quality,
            tag="small",
        )
        thumb_large_id = await _agenerate_and_insert_thumb(
            enterprise_id=enterprise_id, user_id=user_id,
            thread_id=thread_id, parent_asset_id=asset_id,
            content=clean_content, mime=real_mime,
            target_size=settings.chat_asset_thumb_large,
            quality=settings.chat_asset_thumb_quality,
            tag="large",
        )
    except Exception as e:
        # 缩略图失败不阻塞主流程（前端用原图兜底）
        logger.warning("thumb gen failed asset=%s: %s", asset_id[:8], e)
        asset_metrics.record_thumb_failure()

    # 9. INSERT chat_assets（message_uuid=NULL，待 _deferred_persist 绑定）
    row = {
        "id": asset_id,
        "enterprise_id": enterprise_id,
        "user_id": user_id,
        "thread_id": thread_id,
        "message_uuid": None,
        "sha256": sha256,
        "mime": real_mime,
        "size_bytes": len(clean_content),
        "width": width,
        "height": height,
        "duration_ms": duration_ms,
        "thumb_small": thumb_small_id,
        "thumb_large": thumb_large_id,
        "ref_count": 1,
    }
    try:
        await asset_repo.ainsert_asset(row)
    except Exception as e:
        # 唯一键 (enterprise_id, sha256) 碰撞 = 并发上传同 sha 的另一协程先 INSERT 成功
        # 降级到 ref_count+=1 路径（防 race）；其他 DB 错误走文件清理 + re-raise
        from sqlalchemy.exc import IntegrityError
        if not isinstance(e, IntegrityError):
            logger.warning("DB insert failed asset=%s: %s; cleanup file", asset_id[:8], e)
            try:
                await backend.delete(main_key)
            except Exception:
                pass
            asset_metrics.record_upload(
                bytes_in=size, duration=time.monotonic() - t0,
                mime=real_mime, dedup=False, error="db_insert",
            )
            raise

        # race 降级：SELECT 现有 + ref_count++ + 清理本次冗余写入的文件
        logger.info(
            "asset race resolved by dedup: sha=%s new_asset=%s",
            sha256[:16], asset_id[:8],
        )
        try:
            await backend.delete(main_key)
        except Exception:
            pass
        existing = await asset_repo.afetch_asset_by_sha(
            enterprise_id=enterprise_id, sha256=sha256,
        )
        if existing is None:
            # 极端：对方 INSERT 后又删了；retry 整体上传
            raise AssetValidationError(
                "concurrent upload conflict; please retry"
            ) from e
        ok = await asset_repo.aincrement_asset_ref(
            enterprise_id=enterprise_id, asset_id=existing.id,
        )
        if not ok:
            raise AssetValidationError("ref_count inc failed after race") from e
        asset_metrics.record_upload(
            bytes_in=size, duration=time.monotonic() - t0,
            mime=real_mime, dedup=True,
        )
        return AssetUploadResult(
            asset_id=existing.id, sha256=sha256, mime=real_mime,
            size_bytes=existing.size_bytes, width=existing.width,
            height=existing.height, duration_ms=existing.duration_ms,
            thumb_small_id=existing.thumb_small,
            thumb_large_id=existing.thumb_large,
            dedup_hit=True,
        )

    # INSERT 成功路径
    asset_metrics.record_upload(
        bytes_in=size, duration=time.monotonic() - t0,
        mime=real_mime, dedup=False,
    )
    return AssetUploadResult(
        asset_id=asset_id, sha256=sha256, mime=real_mime,
        size_bytes=len(clean_content), width=width, height=height,
        duration_ms=duration_ms,
        thumb_small_id=thumb_small_id, thumb_large_id=thumb_large_id,
        dedup_hit=False,
    )


async def aget_asset(
    *,
    enterprise_id: int,
    asset_id: str,
    range_header: Optional[str] = None,
) -> AssetContent:
    """GET asset（含 LRU touch + Range 透传）。

    不存在/跨租户抛 AssetNotFoundError（routes 翻译为 404，不泄露存在性）。
    """
    # 行锁防 LRU 误清（GET 期间 GC 不能删）
    asset = await asset_repo.afetch_asset_by_id(
        enterprise_id=enterprise_id, asset_id=asset_id, for_update=True,
    )
    if asset is None:
        raise AssetNotFoundError(f"asset not found: {asset_id[:8]}")

    backend = get_storage_backend()
    key = build_asset_key(
        enterprise_id, asset.user_id, asset.sha256, asset.id,
    )
    try:
        data, range_info = await backend.get(key, range_header=range_header)
    except FileNotFoundError as e:
        # DB 行存在但文件丢失（FS 异常 / PV 失联）
        logger.error("asset file missing: id=%s key=%s", asset_id[:8], key)
        raise AssetNotFoundError(f"asset file lost: {asset_id[:8]}") from e

    # touch last_access_at（fire-and-forget；失败仅 WARN）
    try:
        await asset_repo.atouch_asset(enterprise_id=enterprise_id, asset_id=asset_id)
    except Exception as e:
        logger.warning("touch failed asset=%s: %s", asset_id[:8], e)

    return AssetContent(
        data=data, range_info=range_info,
        mime=asset.mime, size_bytes=asset.size_bytes,
        etag=asset.sha256[:16],
    )


async def adelete_asset(
    *,
    enterprise_id: int,
    user_id: int,
    asset_id: str,
) -> int:
    """DELETE asset（owner 校验 + ref_count-1，0 才真删）。

    返剩余 ref_count：0=文件+DB row 已删，>0=仅减计数（仍有引用）。
    """
    asset = await asset_repo.afetch_asset_by_id(
        enterprise_id=enterprise_id, asset_id=asset_id,
    )
    if asset is None:
        raise AssetNotFoundError(f"asset not found: {asset_id[:8]}")
    if asset.user_id != user_id:
        # owner 不符 → 与 NotFound 同样返 404，不泄露存在性
        raise AssetNotFoundError(f"asset not found: {asset_id[:8]}")

    new_ref = await asset_repo.adecrement_asset_ref(
        enterprise_id=enterprise_id, asset_id=asset_id,
    )
    if new_ref is None:
        raise AssetNotFoundError(f"asset not found: {asset_id[:8]}")
    if new_ref > 0:
        return new_ref

    # ref_count=0 → 删文件 + 删 DB row + 删缩略图文件
    backend = get_storage_backend()
    main_key = build_asset_key(
        enterprise_id, asset.user_id, asset.sha256, asset.id,
    )
    try:
        await backend.delete(main_key)
    except Exception as e:
        logger.warning("delete file failed asset=%s: %s", asset_id[:8], e)

    # 删缩略图（如果存在）
    for thumb_id in (asset.thumb_small, asset.thumb_large):
        if not thumb_id:
            continue
        # 缩略图本身是另一个 asset 行；递归调本函数（已 ref_count-=1 过主图，但缩略图是独立行）
        # 简化：缩略图作为内部资产，ref_count 通常=1，直接删 DB + 文件
        try:
            thumb = await asset_repo.afetch_asset_by_id(
                enterprise_id=enterprise_id, asset_id=thumb_id,
            )
            if thumb is not None:
                thumb_key = build_asset_key(
                    enterprise_id, thumb.user_id, thumb.sha256, thumb.id,
                )
                await backend.delete(thumb_key)
                await asset_repo.adelete_asset_row(
                    enterprise_id=enterprise_id, asset_id=thumb_id,
                )
        except Exception as e:
            logger.warning("delete thumb %s failed: %s", thumb_id[:8], e)

    # 删主 DB row
    await asset_repo.adelete_asset_row(
        enterprise_id=enterprise_id, asset_id=asset_id,
    )
    return 0


async def adelete_orphan_assets(
    *,
    enterprise_id: int,
    threshold_hours: Optional[int] = None,
) -> int:
    """GC：删 message_uuid IS NULL AND created_at < NOW() - threshold 的资产。

    返清理掉的资产数。
    """
    threshold = threshold_hours or settings.chat_asset_orphan_threshold_hours
    orphans = await asset_repo.alist_orphan_assets(
        enterprise_id=enterprise_id, threshold_hours=threshold, limit=500,
    )
    if not orphans:
        return 0
    backend = get_storage_backend()
    deleted = 0
    for asset in orphans:
        try:
            main_key = build_asset_key(
                enterprise_id, asset.user_id, asset.sha256, asset.id,
            )
            try:
                await backend.delete(main_key)
            except Exception as e:
                logger.warning("orphan gc delete file %s: %s", asset.id[:8], e)
            await asset_repo.adelete_asset_row(
                enterprise_id=enterprise_id, asset_id=asset.id,
            )
            deleted += 1
        except Exception as e:
            logger.warning("orphan gc asset %s failed: %s", asset.id[:8], e)
    logger.info(
        "orphan gc: enterprise=%d deleted=%d/%d",
        enterprise_id, deleted, len(orphans),
    )
    return deleted


# ============ 内部 helper ============
def _sniff_mime(content: bytes) -> str:
    """用 puremagic 嗅探真实 mime（不信任 client 上传的 declared_mime）。

    puremagic 失败时 fallback 到 declared（已校验白名单）；都失败抛错。
    """
    try:
        import puremagic
        info = puremagic.from_string(content, mime=True)
        if info:
            return str(info)
    except Exception as e:
        logger.warning("magic sniff failed: %s", e)
    raise AssetValidationError("cannot detect mime from magic bytes")


def _strip_exif_and_parse(
    content: bytes, mime: str,
) -> tuple[bytes, Optional[int], Optional[int], Optional[int]]:
    """Pillow 解析图片 + 剥 EXIF。

    返 (clean_content, width, height, duration_ms)。
    EXIF 剥离：ImageOps.exif_transpose 应用方向变换后重建 Image，
    再保存为同格式 → info['exif'] 不会写入新文件。

    GIF：保留多帧 + 解析 duration_ms（Image.info.get('duration') 是单帧时长，
    总时长 = duration * n_frames）。
    """
    from PIL import Image, ImageOps

    src = Image.open(io.BytesIO(content))
    src.load()
    width, height = src.size

    # 计算动图时长（GIF / WEBP 多帧）
    duration_ms: Optional[int] = None
    try:
        n_frames = getattr(src, "n_frames", 1)
        if n_frames > 1:
            single = src.info.get("duration") or 0
            duration_ms = int(single) * n_frames
    except Exception:
        pass

    # 应用方向 + 剥离 EXIF（重开 Image 后 info['exif'] 不再存在）
    # 注意：exif_transpose 不改 src 的 mode；保存时需用同 mime 对应的格式
    if mime == "image/jpeg":
        # 先 exif_transpose 再保存 → 新 JPEG 不带 EXIF
        oriented = ImageOps.exif_transpose(src)
        buf = io.BytesIO()
        oriented.save(buf, format="JPEG", quality=95)
        clean = buf.getvalue()
        # 重新解析宽高（exif_transpose 可能旋转 90°，宽高互换）
        w, h = oriented.size
        return clean, w, h, duration_ms
    elif mime == "image/png":
        oriented = ImageOps.exif_transpose(src)
        buf = io.BytesIO()
        oriented.save(buf, format="PNG")
        clean = buf.getvalue()
        w, h = oriented.size
        return clean, w, h, duration_ms
    elif mime == "image/webp":
        oriented = ImageOps.exif_transpose(src)
        buf = io.BytesIO()
        # save_all=True 保留多帧
        oriented.save(buf, format="WEBP", save_all=n_frames > 1)
        clean = buf.getvalue()
        w, h = oriented.size
        return clean, w, h, duration_ms
    elif mime == "image/gif":
        oriented = ImageOps.exif_transpose(src)
        buf = io.BytesIO()
        oriented.save(buf, format="GIF", save_all=n_frames > 1)
        clean = buf.getvalue()
        w, h = oriented.size
        return clean, w, h, duration_ms
    else:
        # 白名单外的 mime 不应到这里（sniff 阶段已过滤）
        raise AssetValidationError(f"unsupported mime in strip: {mime}")


async def _agenerate_and_insert_thumb(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    parent_asset_id: str,
    content: bytes,
    mime: str,
    target_size: tuple[int, int],
    quality: int,
    tag: str,                                # "small" | "large"
) -> Optional[str]:
    """生成缩略图 + 写文件 + INSERT DB 行，返 thumb asset_id。

    缩略图作为独立 ChatAsset 行：
    - message_uuid 用 "_THUMB_<parent_id>" 占位（非 NULL 防 orphan GC）
    - ref_count=1（主图删除时联动减，但本函数 callers 已直接删 thumb）
    - mime 统一 image/jpeg（PIL 转 JPEG）
    """
    try:
        thumb_bytes = await asyncio.to_thread(
            _gen_thumb_sync, content, mime, target_size, quality,
        )
    except Exception as e:
        logger.warning("thumb gen err tag=%s: %s", tag, e)
        return None

    thumb_id = secrets.token_urlsafe(22)
    sha256 = hashlib.sha256(thumb_bytes).hexdigest()
    backend = get_storage_backend()
    thumb_key = build_asset_key(enterprise_id, user_id, sha256, thumb_id)

    # 写文件（失败 → 返 None，caller 用原图兜底）
    try:
        await backend.put(thumb_key, thumb_bytes)
    except Exception as e:
        logger.warning("thumb put err tag=%s: %s", tag, e)
        return None

    # 用 Pillow 解析宽高（PNG 转出来的 thumb 也是 JPEG 了）
    width, height = _parse_jpeg_size(thumb_bytes)

    # INSERT DB 行（message_uuid 占位符防 GC）
    row = {
        "id": thumb_id,
        "enterprise_id": enterprise_id,
        "user_id": user_id,
        "thread_id": thread_id,
        "message_uuid": f"_THUMB_{parent_asset_id}",
        "sha256": sha256,
        "mime": "image/jpeg",
        "size_bytes": len(thumb_bytes),
        "width": width,
        "height": height,
        "duration_ms": None,
        "thumb_small": None,
        "thumb_large": None,
        "ref_count": 1,
    }
    try:
        await asset_repo.ainsert_asset(row)
    except Exception as e:
        # DB 写失败：清理已写文件，返 None（caller 用原图兜底）
        logger.warning("thumb insert err tag=%s: %s", tag, e)
        try:
            await backend.delete(thumb_key)
        except Exception:
            pass
        return None

    return thumb_id


def _parse_jpeg_size(content: bytes) -> tuple[Optional[int], Optional[int]]:
    """从 JPEG bytes 解析宽高（Pillow；失败返 None, None）。"""
    try:
        from PIL import Image
        src = Image.open(io.BytesIO(content))
        return src.size
    except Exception:
        return None, None


def _gen_thumb_sync(
    content: bytes,
    mime: str,
    target_size: tuple[int, int],
    quality: int,
) -> bytes:
    """生成缩略图（同步；由 asyncio.to_thread 包装调用）。

    target_size 是 Pillow thumbnail 的 (max_w, max_h)；保持宽高比缩放。
    缩略图统一保存为 JPEG（体积小 + EXIF 已剥）。
    """
    from PIL import Image

    src = Image.open(io.BytesIO(content))
    # 转 RGB（PNG 透明通道 / GIF palette 转 JPEG 必需）
    if src.mode not in ("RGB", "L"):
        src = src.convert("RGB")
    src.thumbnail(target_size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    src.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()
