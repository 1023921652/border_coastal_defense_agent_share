"""MinerU RAG 业务编排层。

四个核心入口：
- aparse_preview(file_bytes, filename, mime, document_title) → ParsePreviewResponse（不入库）
- aparse_and_ingest(...) → MineruIngestStats（落盘 + 入库 + 回滚 + 幂等）
- ahierarchical_search(query, ...) → list[MineruSearchResult]（父子 dense）
- afulltext_search(query, ...) → list[MineruSearchResult]（BM25）

策略：
- 复用 document_rag 的 chunking / language 纯函数（直接 import）
- 聚合逻辑从 document_rag 复制 + 扩展（解析 tables/images JSON + 按 seq 排序）
- ingest 用 try/except 包裹，失败调 rollback
- 幂等闸门：content_sha256 → Redis dedup key
- MinerU 解析并发用 MINERU_SEMAPHORE 治理

v2 多租户 + 分类：
- 4 大入口显式接 `enterprise_id: int`（必传，<=0 抛 TenantContextMissingError）
- 入库接 `category_id: int | None`；搜索接 `category_ids: list[int] | None`
- MySQL 元信息（mineru_documents / mineru_categories）双写：fire-and-forget，
  MySQL 失败仅 WARN 不阻塞 Milvus 主路径（与 chat_history 持久化策略一致）
- Milvus filter 表达式：`enterprise_id == X [and category_id in [A,B]]`
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import re
import zlib
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.time import now_bj_naive
from app.notifications.ops_alert import areport_service_error
from app.agent.rag.document_rag.chunking import chunk_by_sentences
from app.agent.rag.document_rag.language import detect_language
from app.agent.rag.embedding import embeddings
from app.agent.rag.mineru_rag import raw_files
from app.agent.rag.mineru_rag import repository as repo
from app.agent.rag.mineru_rag import repository_mysql as repo_mysql
from app.agent.rag.mineru_rag import tasks as task_store
from app.agent.rag.parser.adapter import (
    adapt,
    truncate_images_json,
    truncate_tables_json,
)
from app.agent.rag.parser.client import call_mineru
from app.agent.rag.parser.raw_md import extract_raw_markdown
from app.agent.rag.milvus_lifecycle import ensure_loaded
from app.agent.rag.mineru_rag.schemas import (
    RETRIEVAL_MODE_DENSE,
    RETRIEVAL_MODE_FULLTEXT,
)
from app.agent.rag.mineru_rag.milvus_client import (
    aensure_collections_loaded,
    get_async_milvus_client,
)
from app.agent.rag.mineru_rag.rollback import rollback_ingest
from app.agent.rag.mineru_rag.schemas import aensure_collections
from app.agent.rag.schemas import (
    ImageInline,
    MineruChapterOut,
    MineruIngestStats,
    MineruSearchResult,
    ParsedChapter,
    ParsePreviewResponse,
    SentenceHit,
    TableInline,
)
# 注意：TenantContextMissingError 不在顶部 import；service 被 __init__.py 加载，
# 顶层 import 会触发 app.agent.tool 包初始化 → mineru_rag.tools → service 循环。
# 改为 _require_enterprise_id 内 lazy import。

logger = logging.getLogger(__name__)

# MinerU 解析并发上限（避免单 pod 同时跑 N 个长任务）
_MINERU_SEMAPHORE = asyncio.Semaphore(settings.mineru_parse_concurrency)

# 防 _apersist_document_meta fire-and-forget task 被 GC
_bg_meta_tasks: set[asyncio.Task] = set()


def _require_enterprise_id(enterprise_id: int) -> int:
    """校验 enterprise_id 必为正整数；否则抛 TenantContextMissingError。

    service 入口（ingest / search / list / delete）必须先校验，避免脏数据
    写入 Milvus enterprise_id=0 / 负数（与 defense / chat_history 一致）。
    """
    # lazy import 防 circular：app.agent.tool.__init__ 会拉 mineru_rag.tools → service
    from app.agent.tool._shared.exceptions import TenantContextMissingError

    try:
        eid = int(enterprise_id)
    except (TypeError, ValueError):
        raise TenantContextMissingError(
            f"enterprise_id invalid: {enterprise_id!r}"
        )
    if eid <= 0:
        raise TenantContextMissingError(
            f"enterprise_id must be positive, got {eid}"
        )
    return eid


def _build_filter(
    enterprise_id: int,
    category_ids: Optional[list[int]] = None,
) -> str:
    """构造 Milvus filter 表达式：必带 enterprise_id（租户隔离）。

    category_ids（去重过滤后）非空时追加 `category_id in [A,B,...]`。
    单元素用 == 更高效（Milvus INVERTED 索引对单值等值最优）。

    本函数不校验 category_ids 合法性（caller 责任：avalidate_category_ids）。
    """
    eid = _require_enterprise_id(enterprise_id)
    parts: list[str] = [f"enterprise_id == {eid}"]
    if category_ids:
        # 再次保险：过滤非法值 + 去重保序
        uniq = list(dict.fromkeys(int(c) for c in category_ids if c > 0))
        if uniq:
            if len(uniq) == 1:
                parts.append(f"category_id == {uniq[0]}")
            else:
                joined = ",".join(str(c) for c in uniq)
                parts.append(f"category_id in [{joined}]")
    return " and ".join(parts)


async def _apersist_document_meta(
    *,
    enterprise_id: int,
    document_id: int,
    document_title: str,
    category_id: Optional[int],
    original_filename: str | None,
    size_bytes: int | None,
    content_sha256: str | None,
    mime_type: str | None,
    chapter_count: int,
    created_by_user_id: int | None,
    folder_id: Optional[int] = None,
    visibility: Optional[str] = None,
    owner_user_id: Optional[int] = None,
) -> None:
    """MySQL 元信息 upsert（fire-and-forget：失败仅 WARN，不阻塞 Milvus 主路径）。

    与 chat_history 持久化策略一致：MySQL 是真相源但容错优先；写入失败时
    Milvus 已成功，下次同文件上传会自动追写（同 did 复用 row）。

    v3：folder_id / visibility / owner_user_id 仅在 INSERT 路径写入；
    UPDATE 路径（同 did 已存在）不动这三字段（避免 fire-and-forget 误覆盖
    用户已通过 PATCH 修改的 folder / visibility / owner）。
    """
    try:
        await repo_mysql.aupsert_document(
            enterprise_id=enterprise_id,
            document_id=document_id,
            document_title=document_title,
            category_id=category_id,
            original_filename=original_filename,
            size_bytes=size_bytes,
            content_sha256=content_sha256,
            mime_type=mime_type,
            chapter_count=chapter_count,
            created_by_user_id=created_by_user_id,
            folder_id=folder_id,
            visibility=visibility or "private",
            owner_user_id=owner_user_id,
        )
    except Exception as e:
        logger.exception(
            "[mineru_rag] persist document meta failed (non-fatal): "
            "eid=%d did=%d title=%r",
            enterprise_id, document_id, document_title,
        )
        # 运维通知：MySQL 元信息写入失败（create_task 已拷贝 contextvar 可取
        # uid；eid 显式传——本函数参数即真相源）
        await areport_service_error("mysql", "aupsert_document", e, eid=enterprise_id)
        # 入 Redis pending 队列，等 lifespan 启动期对账；dedup 命中已不依赖此通道
        try:
            await task_store.mark_meta_pending(
                enterprise_id=enterprise_id,
                document_id=document_id,
                payload={
                    "enterprise_id": enterprise_id,
                    "document_id": document_id,
                    "document_title": document_title,
                    "category_id": category_id,
                    "original_filename": original_filename,
                    "size_bytes": size_bytes,
                    "content_sha256": content_sha256,
                    "mime_type": mime_type,
                    "chapter_count": chapter_count,
                    "created_by_user_id": created_by_user_id,
                    "folder_id": folder_id,
                    "visibility": visibility,
                    "owner_user_id": owner_user_id,
                },
            )
        except Exception:
            logger.exception(
                "[mineru_rag] mark_meta_pending failed (non-fatal): eid=%d did=%d",
                enterprise_id, document_id,
            )


def _fire_and_forget_document_meta(
    *,
    enterprise_id: int,
    document_id: int,
    document_title: str,
    category_id: Optional[int],
    original_filename: str | None,
    size_bytes: int | None,
    content_sha256: str | None,
    mime_type: str | None,
    chapter_count: int,
    created_by_user_id: int | None,
    folder_id: Optional[int] = None,
    visibility: Optional[str] = None,
    owner_user_id: Optional[int] = None,
) -> None:
    """非阻塞触发 MySQL 元信息写入；task 加入全局集防 GC。"""
    task = asyncio.create_task(
        _apersist_document_meta(
            enterprise_id=enterprise_id,
            document_id=document_id,
            document_title=document_title,
            category_id=category_id,
            original_filename=original_filename,
            size_bytes=size_bytes,
            content_sha256=content_sha256,
            mime_type=mime_type,
            chapter_count=chapter_count,
            created_by_user_id=created_by_user_id,
            folder_id=folder_id,
            visibility=visibility,
            owner_user_id=owner_user_id,
        )
    )
    _bg_meta_tasks.add(task)
    task.add_done_callback(_bg_meta_tasks.discard)


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _parse_tables_json(raw: str | None) -> list[TableInline]:
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except Exception:
        logger.exception("_parse_tables_json: json.loads failed: %r", raw[:200])
        return []
    if not isinstance(items, list):
        return []
    out: list[TableInline] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            out.append(
                TableInline(
                    seq=int(it.get("seq", 0)),
                    table_title=it.get("table_title"),
                    table_html=it.get("table_html", ""),
                    table_markdown=it.get("table_markdown", ""),
                    page_idx=int(it.get("page_idx", 0)),
                )
            )
        except Exception:
            logger.exception("_parse_tables_json: bad item: %r", it)
    return sorted(out, key=lambda x: x.seq)


def _parse_images_json(raw: str | None) -> list[ImageInline]:
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except Exception:
        logger.exception("_parse_images_json: json.loads failed: %r", raw[:200])
        return []
    if not isinstance(items, list):
        return []
    out: list[ImageInline] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            out.append(
                ImageInline(
                    seq=int(it.get("seq", 0)),
                    image_title=it.get("image_title"),
                    image_sha=it.get("image_sha", ""),
                    image_path=it.get("image_path"),
                    page_idx=int(it.get("page_idx", 0)),
                )
            )
        except Exception:
            logger.exception("_parse_images_json: bad item: %r", it)
    return sorted(out, key=lambda x: x.seq)


# ==========================================
# parse preview
# ==========================================
async def aparse_preview(
    *,
    file_bytes: bytes,
    filename: str,
    mime: str,
    document_title: str,
) -> ParsePreviewResponse:
    """只解析不入库；供 /parse 端点。"""
    from app.agent.rag.parser._security import validate_upload

    validate_upload(filename=filename, content=file_bytes, mime=mime)
    async with _MINERU_SEMAPHORE:
        zip_bytes = await call_mineru(file_bytes=file_bytes, filename=filename)
    parsed = adapt(zip_bytes, document_title, settings.mineru_min_chapter_chars)
    # adapter 输出的 parser.TableInline / parser.ImageInline 与 schemas.TableInline /
    # schemas.ImageInline 字段一致但 Pydantic v2 按实例类型区分，必须经 model_dump →
    # model_validate 显式转换一次。
    chapters = [
        ParsedChapter(
            chapter_id=c.chapter_id,
            chapter_title=c.chapter_title,
            chapter_text="\n".join(c.paragraphs),
            paragraphs=c.paragraphs,
            tables=[TableInline.model_validate(t.model_dump()) for t in c.tables],
            images=[ImageInline.model_validate(i.model_dump()) for i in c.images],
        )
        for c in parsed.chapters
    ]
    return ParsePreviewResponse(
        document_title=parsed.document_title,
        document_id=parsed.document_id,
        chapters=chapters,
        table_count=sum(len(c.tables) for c in chapters),
        image_count=sum(len(c.images) for c in chapters),
    )


async def aparse_document_raw(
    *,
    file_bytes: bytes,
    filename: str,
    mime: str,
    document_title: str,
) -> "DocumentRawPreviewResponse":
    """原始文档预览：调 MinerU 拿 ZIP → 读 .md 文件 + images/* 字节，不做章节切分。

    与 `aparse_preview` 区别：
    - aparse_preview：经 adapter 切章节、丢原始 md、图片仅给 sha（RAG 索引前预览）
    - 本函数：保留 MinerU 原始 .md（含表格 HTML 标签）+ 图片 base64 inline（文档浏览）

    不入库、不落盘、不签 sha256/Redis，与 aparse_preview 一致。
    """
    # lazy import：raw_md 仅本函数用到，避免顶层 import 噪音
    import base64

    from app.agent.rag.parser._security import validate_upload
    from app.agent.rag.parser.raw_md import (
        extract_raw_images,
        extract_raw_markdown,
        sniff_image_mime,
    )
    from app.agent.rag.schemas import DocumentRawPreviewResponse, RawImageItem

    validate_upload(filename=filename, content=file_bytes, mime=mime)
    async with _MINERU_SEMAPHORE:
        zip_bytes = await call_mineru(file_bytes=file_bytes, filename=filename)

    # extract 内部抛 ValueError（ZIP 结构异常 / .md 缺失）；接口层映射 422
    markdown_text = extract_raw_markdown(zip_bytes)
    images_dict = extract_raw_images(zip_bytes)

    images: list[RawImageItem] = []
    for sha, blob in images_dict.items():
        img_mime = sniff_image_mime(blob)
        b64 = base64.b64encode(blob).decode("ascii")
        images.append(RawImageItem(
            sha=sha,
            data_url=f"data:{img_mime};base64,{b64}",
            mime=img_mime,
            size_bytes=len(blob),
        ))

    return DocumentRawPreviewResponse(
        document_title=document_title,
        markdown=markdown_text,
        images=images,
        image_count=len(images),
        size_bytes=len(markdown_text),
    )


# ==========================================
# ingest
# ==========================================
async def aparse_and_ingest(
    *,
    file_bytes: bytes,
    filename: str,
    mime: str,
    document_title: str,
    enterprise_id: int,
    category_id: Optional[int] = None,
    created_by_user_id: Optional[int] = None,
    folder_id: Optional[int] = None,
    visibility: Optional[str] = None,
) -> MineruIngestStats:
    """完整入库流程；任一步失败自动 rollback。

    幂等：先查 content_sha256 → Redis dedup key；命中直接返回 already_ingested=True。

    v2：enterprise_id 必传（租户隔离强制）；category_id 可空（None → Milvus -1 哨兵）。
    MySQL mineru_documents 元信息 fire-and-forget 双写。

    v3：folder_id / visibility 透传给 MySQL 元信息（INSERT 时写入；
    UPDATE 路径不改）。visibility 默认 private（保守：用户主动改 public）。

    v3.1：文档 visibility / owner_user_id 强制继承父 category（与 acreate_folder
    line 1410-1411 一致）。caller 传 visibility 入参仅作 override 候选；只要
    category_id 非 None 且查得到，cat.visibility / cat.owner_user_id 优先。
    category_id 为 None（未分类）或 category 被并发删除 → fallback 用入参默认值。
    """
    from app.agent.rag.parser._security import validate_upload

    eid = _require_enterprise_id(enterprise_id)

    validate_upload(filename=filename, content=file_bytes, mime=mime)

    content_sha256 = _sha256_bytes(file_bytes)
    existing_doc_id = await task_store.get_dedup_document_id(
        enterprise_id=eid, content_sha256=content_sha256,
    )
    if existing_doc_id is not None:
        logger.info(
            "ingest idempotent hit: sha256=%s... doc_id=%d",
            content_sha256[:12], existing_doc_id,
        )
        # dedup 命中：不写 MySQL，不写 Milvus，仅返回 existing_category_id 给前端做提示。
        # 旧版本此处会 fire-and-forget MySQL upsert 把 category_id 改成新传入值，
        # 导致 MySQL 与 Milvus 数据漂移（count 走 MySQL / list 走 Milvus 不一致）。
        # 跨知识库「移动」是显式操作（已有 aupdate_document_folder 接口）。
        existing_cat: Optional[int] = None
        try:
            existing_doc = await repo_mysql.aget_document(
                enterprise_id=eid, document_id=int(existing_doc_id),
            )
            if existing_doc is not None:
                existing_cat = existing_doc.category_id
        except Exception:
            logger.exception(
                "[mineru_rag] dedup hit: fetch existing doc meta failed (non-fatal): "
                "eid=%d did=%d",
                eid, existing_doc_id,
            )
        return MineruIngestStats(
            inserted_chapters=0,
            inserted_sentences=0,
            inserted_tables=0,
            inserted_images=0,
            original_filename=filename,
            content_sha256=content_sha256,
            already_ingested=True,
            document_id=int(existing_doc_id),
            category_id=existing_cat,
            existing_category_id=existing_cat,
        )

    # document_id 由 document_title CRC32 决定（与 document_rag 一致）
    document_id = zlib.crc32(document_title.encode("utf-8"))

    # 解析阶段（并发治理）
    async with _MINERU_SEMAPHORE:
        zip_bytes = await call_mineru(file_bytes=file_bytes, filename=filename)
    parsed = adapt(zip_bytes, document_title, settings.mineru_min_chapter_chars)
    if not parsed.chapters:
        raise RuntimeError(
            f"mineru produced 0 non-empty chapters for document_title={document_title!r}"
        )

    # 落盘原文件 + meta（status=pending）
    # 全流程 try 保护：save_original / _aingest_parsed / finalize_meta / set_dedup 任一步
    # 失败都 rollback，避免 Milvus 已写但 dedup key 没写导致的重插重复入库
    try:
        raw_files.save_original(
            file_bytes=file_bytes,
            purified_filename=filename,
            mime_type=mime,
            document_id=document_id,
            content_sha256=content_sha256,
            extra_meta={
                "document_title": document_title,
                "chapter_count": len(parsed.chapters),
                "table_count": sum(len(c.tables) for c in parsed.chapters),
                "image_count": sum(len(c.images) for c in parsed.chapters),
            },
        )

        # 持久化 MinerU 输出的完整 markdown（供后续 /documents/{id}/markdown 直读，
        # 避免 Milvus chapter 重建丢失表格 / 图片位置）。
        # 异常隔离：失败仅 WARN，不阻塞 RAG 主路径；端点 fallback 到 Milvus 重建。
        try:
            raw_md_text = extract_raw_markdown(zip_bytes)
            if raw_md_text:
                raw_files.save_markdown(
                    document_id=document_id, markdown=raw_md_text,
                )
        except Exception:
            logger.warning(
                "[mineru_rag] save_markdown failed doc_id=%d (non-fatal, "
                "preview will fallback to Milvus rebuild)",
                document_id, exc_info=True,
            )

        stats = await _aingest_parsed(
            parsed=parsed,
            document_id=document_id,
            image_blobs=parsed.images_zip_bytes,
            enterprise_id=eid,
            category_id=category_id,
        )

        # 成功：更新 meta + 写 dedup key
        raw_files.finalize_meta(
            document_id,
            status="ready",
            updates={
                "chapter_count": stats.inserted_chapters,
                "table_count": stats.inserted_tables,
                "image_count": stats.inserted_images,
            },
        )
        await task_store.set_dedup_document_id(
            enterprise_id=eid, content_sha256=content_sha256, document_id=document_id,
        )
    except Exception as e:
        logger.exception(
            "ingest failed, rolling back: doc_id=%d title=%r err=%s",
            document_id, document_title, e,
        )
        await rollback_ingest(document_id, drop_files=True)
        raise

    stats.original_filename = filename
    stats.content_sha256 = content_sha256

    # 文档 visibility / owner_user_id 继承父 category（与 acreate_folder 一致）。
    # category_id 为 None（未分类）或并发删除 → fallback 用入参 visibility / created_by
    doc_visibility: Optional[str] = visibility
    doc_owner_user_id: Optional[int] = created_by_user_id
    if category_id is not None:
        try:
            cat = await repo_mysql.aget_category(
                enterprise_id=eid, category_id=category_id,
            )
            if cat is not None:
                doc_visibility = cat.visibility
                doc_owner_user_id = cat.owner_user_id
        except Exception:
            # 查询失败不阻塞 ingest 主路径（MySQL 元信息本就 fire-and-forget）
            logger.exception(
                "[mineru_rag] inherit category visibility failed (fallback to default): "
                "eid=%d category_id=%d",
                eid, category_id,
            )

    # fire-and-forget MySQL 元信息（失败不阻塞；统计已正确返）
    _fire_and_forget_document_meta(
        enterprise_id=eid,
        document_id=int(document_id),
        document_title=document_title,
        category_id=category_id,
        original_filename=filename,
        size_bytes=len(file_bytes),
        content_sha256=content_sha256,
        mime_type=mime,
        chapter_count=stats.inserted_chapters,
        created_by_user_id=created_by_user_id,
        folder_id=folder_id,
        visibility=doc_visibility,
        owner_user_id=doc_owner_user_id,
    )
    return stats


async def _aingest_parsed(
    *,
    parsed,
    document_id: int,
    image_blobs: dict[str, bytes],
    enterprise_id: int,
    category_id: Optional[int] = None,
) -> MineruIngestStats:
    """落盘图片 → 插 chapter → 切 chunk + embed → 插 sentence。

    任一步抛异常由上层 rollback。

    v2：chapter_rows / sentence_meta 强制写 enterprise_id；category_id None 时
    用 -1 哨兵（Milvus 不支持 nullable；MySQL 真值 NULL ↔ Milvus -1）。
    """
    client = await get_async_milvus_client()
    await aensure_collections(client)

    eid = _require_enterprise_id(enterprise_id)
    # Milvus 不支持 nullable INT64，category_id 用 -1 哨兵
    milvus_category_id = -1 if category_id is None else int(category_id)

    # 1. 落盘图片，拿到 (sha → rel_path) 映射
    sha_to_rel = dict(raw_files.save_images(image_blobs, document_id))

    # 2. 构建 chapter rows
    chapter_rows: list[dict] = []
    flat_meta: list[dict] = []
    for ch in parsed.chapters:
        full_text = "\n".join(ch.paragraphs)
        language = detect_language(full_text)
        tables_payload = [
            {
                "seq": t.seq,
                "table_title": t.table_title,
                "table_html": t.table_html,
                "table_markdown": t.table_markdown,
                "page_idx": t.page_idx,
            }
            for t in ch.tables
        ]
        images_payload = [
            {
                "seq": im.seq,
                "image_title": im.image_title,
                "image_sha": im.image_sha,
                "image_path": sha_to_rel.get(im.image_sha) or im.image_path,
                "page_idx": im.page_idx,
            }
            for im in ch.images
        ]
        tables_json = truncate_tables_json(
            document_id, ch.chapter_id, json.dumps(tables_payload, ensure_ascii=False)
        )
        images_json = truncate_images_json(
            document_id, ch.chapter_id, json.dumps(images_payload, ensure_ascii=False)
        )
        chapter_rows.append(
            {
                "enterprise_id": eid,
                "category_id": milvus_category_id,
                "chapter_id": ch.chapter_id,
                "document_id": document_id,
                "document_title": parsed.document_title,
                "chapter_title": ch.chapter_title,
                "chapter_text": full_text,
                "language": language,
                "char_count": len(full_text),
                "tables": tables_json,
                "images": images_json,
            }
        )
        flat_meta.append(
            {
                "document_id": document_id,
                "document_title": parsed.document_title,
                "chapter_id": ch.chapter_id,
                "chapter_title": ch.chapter_title,
                "paragraphs": ch.paragraphs,
            }
        )

    inserted_chapters = await repo.ainsert_chapters(client, chapter_rows)

    # 3. 切 chunk + embed + 插 sentence
    sentence_meta: list[dict] = []
    sentence_texts: list[str] = []
    for meta in flat_meta:
        chunks = chunk_by_sentences(
            meta["paragraphs"],
            window_size=settings.rag_chunk_window_size,
            step=settings.rag_chunk_step,
            min_chars=settings.mineru_min_chunk_chars,
        )
        for idx, chunk_text in enumerate(chunks):
            sentence_texts.append(chunk_text)
            sentence_meta.append(
                {
                    "chunk_text": chunk_text,
                    "enterprise_id": eid,
                    "category_id": milvus_category_id,
                    "document_id": meta["document_id"],
                    "chapter_id": meta["chapter_id"],
                    "chunk_index": idx,
                    "char_count": len(chunk_text),
                    "document_title": meta["document_title"],
                    "chapter_title": meta["chapter_title"],
                }
            )

    if sentence_texts:
        logger.info(
            "[mineru_rag] embedding %d chunks (doc_id=%d)...",
            len(sentence_texts), document_id,
        )
        vectors = await embeddings.aembed_documents(sentence_texts)
        sentence_rows = [{**m, "dense_vector": v} for m, v in zip(sentence_meta, vectors)]
        inserted_sentences = await repo.ainsert_sentences(client, sentence_rows)
    else:
        inserted_sentences = 0

    inserted_tables = sum(len(c.tables) for c in parsed.chapters)
    inserted_images = len(sha_to_rel)

    logger.info(
        "[mineru_rag] ingest done: doc_id=%d chapters=%d sentences=%d tables=%d images=%d",
        document_id, inserted_chapters, inserted_sentences,
        inserted_tables, inserted_images,
    )
    return MineruIngestStats(
        inserted_chapters=inserted_chapters,
        inserted_sentences=inserted_sentences,
        inserted_tables=inserted_tables,
        inserted_images=inserted_images,
    )


# ==========================================
# dense hierarchical search
# ==========================================
async def ahierarchical_search(
    query: str,
    *,
    enterprise_id: int,
    category_ids: Optional[list[int]] = None,
) -> list[MineruSearchResult]:
    """父子检索：sentence HNSW top-N → 聚合 chapter。

    v2：enterprise_id 必传（租户隔离）；category_ids 可选 OR 过滤。
    category_ids 合法性由 caller 校验（avalidate_category_ids），本函数仅过滤 <=0。
    """
    eid = _require_enterprise_id(enterprise_id)
    logger.info(
        "[mineru_rag] hierarchical_search START query=%r eid=%d cats=%s",
        query, eid, category_ids,
    )
    # @tool 直调路径绕过 API 层 _ensure_ready，server 重启后 load 易失，先兜底
    await aensure_collections_loaded()
    client = await get_async_milvus_client()
    instruct_query = f"Instruct: 查询相关概念\\nQuery: {query}"
    query_vec = await embeddings.aembed_query(instruct_query)

    filter_expr = _build_filter(eid, category_ids)
    hits = await repo.asearch_sentences(
        client, query_vec, limit=settings.rag_search_limit, filter_expr=filter_expr,
    )
    if not hits:
        return []

    doc_scores: dict[int, float] = {}
    doc_titles: dict[int, str] = {}
    doc_hits: dict[int, list[SentenceHit]] = defaultdict(list)
    chap_scores: dict[int, dict[int, float]] = defaultdict(dict)

    for h in hits:
        entity = h.get("entity", {}) or {}
        score = float(h.get("distance", 0.0))
        doc_id = entity.get("document_id")
        chap_id = entity.get("chapter_id")
        chunk_text = entity.get("chunk_text", "")
        if doc_id is None or chap_id is None:
            continue
        doc_scores[doc_id] = max(doc_scores.get(doc_id, score), score)
        doc_titles.setdefault(doc_id, entity.get("document_title", ""))
        doc_hits[doc_id].append(
            SentenceHit(chapter_id=chap_id, chunk_text=chunk_text, score=score)
        )
        chap_scores[doc_id][chap_id] = max(
            chap_scores[doc_id].get(chap_id, score), score
        )

    ranked_docs, dropped = _filter_docs_by_threshold(
        doc_scores, settings.rag_dense_score_threshold,
    )
    top_docs = ranked_docs[:settings.rag_top_docs]
    if settings.rag_dense_score_threshold > 0 and dropped:
        logger.info(
            "[mineru_rag] dense 阈值过滤 threshold=%.3f 滤掉 %d 篇: %s",
            settings.rag_dense_score_threshold, dropped,
            {d: round(doc_scores[d], 3) for d in ranked_docs[len(top_docs):]},
        )

    return await _aaggregate(
        client=client,
        doc_scores=doc_scores,
        doc_titles=doc_titles,
        doc_hits=doc_hits,
        chap_scores=chap_scores,
        top_docs=top_docs,
        retrieval_mode=RETRIEVAL_MODE_DENSE,
        with_sentence_hits=True,
        filter_expr=filter_expr,
        mode_suffix=(
            f"；相关度阈值{settings.rag_dense_score_threshold:.2f}过滤"
            f"(候选{len(ranked_docs)}篇→保留{len(top_docs)}篇)"
            if settings.rag_dense_score_threshold > 0 else ""
        ),
    )


async def afulltext_search(
    query: str,
    *,
    enterprise_id: int,
    category_ids: Optional[list[int]] = None,
) -> list[MineruSearchResult]:
    """BM25 全文检索 chapter。

    v2：enterprise_id 必传；category_ids 可选 OR 过滤。
    """
    eid = _require_enterprise_id(enterprise_id)
    logger.info(
        "[mineru_rag] fulltext_search START query=%r eid=%d cats=%s",
        query, eid, category_ids,
    )
    # @tool 直调路径绕过 API 层 _ensure_ready，server 重启后 load 易失，先兜底
    await aensure_collections_loaded()
    client = await get_async_milvus_client()
    analyzer_name = detect_language(query)
    filter_expr = _build_filter(eid, category_ids)
    hits = await repo.asearch_chapters_by_bm25(
        client, query, settings.rag_bm25_search_limit, analyzer_name,
        filter_expr=filter_expr,
    )
    if not hits:
        return []

    doc_scores: dict[int, float] = {}
    doc_titles: dict[int, str] = {}
    chap_scores: dict[int, dict[int, float]] = defaultdict(dict)

    for h in hits:
        entity = h.get("entity", {}) or {}
        score = float(h.get("distance", 0.0))
        doc_id = entity.get("document_id")
        chap_id = entity.get("chapter_id")
        if doc_id is None or chap_id is None:
            continue
        doc_scores[doc_id] = max(doc_scores.get(doc_id, score), score)
        doc_titles.setdefault(doc_id, entity.get("document_title", ""))
        chap_scores[doc_id][chap_id] = max(
            chap_scores[doc_id].get(chap_id, score), score
        )

    ranked_docs, dropped = _filter_docs_by_threshold(
        doc_scores, settings.rag_bm25_score_threshold,
    )
    top_docs = ranked_docs[:settings.rag_top_docs]
    if settings.rag_bm25_score_threshold > 0 and dropped:
        logger.info(
            "[mineru_rag] bm25 阈值过滤 threshold=%.3f 滤掉 %d 篇: %s",
            settings.rag_bm25_score_threshold, dropped,
            {d: round(doc_scores[d], 3) for d in ranked_docs[len(top_docs):]},
        )

    return await _aaggregate(
        client=client,
        doc_scores=doc_scores,
        doc_titles=doc_titles,
        doc_hits=defaultdict(list),
        chap_scores=chap_scores,
        top_docs=top_docs,
        retrieval_mode=RETRIEVAL_MODE_FULLTEXT,
        with_sentence_hits=False,
        filter_expr=filter_expr,
        mode_suffix=(
            f"；相关度阈值{settings.rag_bm25_score_threshold:.2f}过滤"
            f"(候选{len(ranked_docs)}篇→保留{len(top_docs)}篇)"
            if settings.rag_bm25_score_threshold > 0 else ""
        ),
    )


def _safe_score(v: float) -> float:
    """NaN 分数防御：视为 0.0（Milvus 异常数据不 crash 检索/排序）。"""
    return 0.0 if math.isnan(v) else v


def _filter_docs_by_threshold(
    doc_scores: dict[int, float], threshold: float,
) -> tuple[list[int], int]:
    """按相关性阈值过滤文档并按分数降序返回。

    - threshold <= 0：不过滤（向后兼容，行为与原排序硬切一致）
    - NaN 分数防御：视为 0.0 处理（Milvus 异常数据不 crash 检索）
    - 先过滤再由 caller 切 [:settings.rag_top_docs]：top_docs 可能不满 N 或为空
      （宁可无结果不可噪声，空列表由 tools 层兜底提示）

    Returns: (降序 doc_id 列表, 被过滤数量)
    """
    def _safe(d: int) -> float:
        return _safe_score(doc_scores[d])

    ranked = sorted(doc_scores.keys(), key=_safe, reverse=True)
    kept = (
        [d for d in ranked if _safe(d) >= threshold]
        if threshold > 0 else ranked
    )
    return kept, len(ranked) - len(kept)


async def _aaggregate(
    *,
    client,
    doc_scores: dict[int, float],
    doc_titles: dict[int, str],
    doc_hits: dict[int, list[SentenceHit]],
    chap_scores: dict[int, dict[int, float]],
    top_docs: list[int],
    retrieval_mode: str,
    with_sentence_hits: bool,
    filter_expr: Optional[str] = None,
    mode_suffix: str = "",
) -> list[MineruSearchResult]:
    """聚合 top_docs → chapters 详情。

    filter_expr：透传 enterprise_id (+ category) 过滤给 aquery_chapters_by_document，
                 防止聚合阶段跨租户 leak chapter 详情。
    """
    results: list[MineruSearchResult] = []
    for doc_id in top_docs:
        chapters = await repo.aquery_chapters_by_document(
            client, doc_id, filter_expr=filter_expr,
        )
        if not chapters:
            continue
        doc_char_count = sum(int(ch.get("char_count", 0)) for ch in chapters)
        document_title = chapters[0].get(
            "document_title", doc_titles.get(doc_id, "")
        )

        if doc_char_count < settings.rag_char_count_threshold:
            selected = sorted(chapters, key=lambda c: c.get("chapter_id", 0))
            mode_detail = (
                f"整篇文档返回模式 (全文字数 {doc_char_count} < {settings.rag_char_count_threshold})"
            )
        else:
            # 相关性优先：保持分数降序，chapters[0] 恒为最相关章节。
            # 前端 fulltext 模式 sentence_hits 恒空、回退展示 chapters[0]，
            # 若按 chapter_id 重排会把低分章排到首位（用户看到错误章节的根因）。
            # NaN 防御与 _filter_docs_by_threshold._safe 同约定。
            selected = sorted(
                chapters,
                key=lambda c: _safe_score(chap_scores[doc_id].get(c.get("chapter_id"), 0.0)),
                reverse=True,
            )[:settings.rag_top_chapters]
            mode_detail = (
                f"最高评分{settings.rag_top_chapters}章节返回模式 (全文字数 {doc_char_count} "
                f">= {settings.rag_char_count_threshold})"
            )
        mode = f"[{retrieval_mode}] {mode_detail}{mode_suffix}"

        sentence_hits = doc_hits.get(doc_id, []) if with_sentence_hits else []
        chapter_outs = [
            MineruChapterOut(
                chapter_id=int(c.get("chapter_id", 0)),
                chapter_title=c.get("chapter_title", ""),
                chapter_text=c.get("chapter_text", ""),
                char_count=int(c.get("char_count", 0)),
                chapter_score=_safe_score(
                    chap_scores[doc_id].get(c.get("chapter_id"), 0.0)
                ),
                tables=_parse_tables_json(c.get("tables")),
                images=_parse_images_json(c.get("images")),
            )
            for c in selected
        ]
        results.append(
            MineruSearchResult(
                document_id=doc_id,
                document_title=document_title,
                document_score=doc_scores[doc_id],
                char_count=doc_char_count,
                retrieval_mode=mode,
                chapters=chapter_outs,
                sentence_hits=sentence_hits,
            )
        )
    return results


# ==========================================
# list / delete
# ==========================================
async def alist_documents(
    *,
    enterprise_id: int,
    category_id: Optional[int] = None,
    folder_id: Optional[int] = None,
    uncategorized: bool = False,
):
    """列表（document 维度聚合）。复用 document_rag 的 DocumentSummary。

    **MySQL-first**：MySQL 是结构化真相源（唯一键 + FK + 索引 + visibility 过滤）；
    Milvus 仅按 document_id IN [...] 聚合 chapter_count / total_chars，不再参与
    category_id 过滤。这样保证 count（MySQL GROUP BY）与 len(list) 严格一致，
    避免 dedup 命中跨库重传时 MySQL↔Milvus 漂移导致的 count≠list 长度 bug。

    folder_id 语义（与 repo_mysql.alist_documents 对齐）：
    - folder_id=int → 只返该文件夹下的文档
    - folder_id=None → 显式只返根目录文档（folder_id IS NULL），
      防止知识库根列表混入子文件夹文档（双显 bug）。
      需要看全部的场景（导出）请直接调 repo_mysql.alist_documents(root_only=False)。

    uncategorized=True：显式查 category_id IS NULL（虚拟「未分类」条目入口），
    与 category_id 互斥。
    """
    from app.agent.rag.schemas import DocumentSummary

    eid = _require_enterprise_id(enterprise_id)

    # 1) MySQL 拉文档行（结构化过滤：eid + 可选 category_id + folder 语义）
    meta_list = await repo_mysql.alist_documents(
        enterprise_id=eid,
        category_id=category_id,
        folder_id=folder_id,
        include_invisible=True,  # 与旧行为对齐：服务层不做 visibility 过滤
        root_only=(folder_id is None),  # 根目录视图排除子文件夹文档
        uncategorized=uncategorized,
    )
    if not meta_list:
        return []

    # 2) Milvus 按 document_id IN [...] 聚合 chapter_count + total_chars（不再按 category_id 过滤）
    doc_ids = [m.document_id for m in meta_list]
    client = await get_async_milvus_client()
    # 构造纯 doc_id filter（不含 category_id，避免漂移）
    parts: list[str] = [f"enterprise_id == {eid}"]
    if len(doc_ids) == 1:
        parts.append(f"document_id == {doc_ids[0]}")
    else:
        joined = ",".join(str(d) for d in doc_ids)
        parts.append(f"document_id in [{joined}]")
    filter_expr = " and ".join(parts)

    agg: dict[int, dict] = {}
    try:
        rows = await repo.aquery_all_chapters(client, filter_expr=filter_expr)
        for r in rows:
            doc_id = r.get("document_id")
            if doc_id is None:
                continue
            agg.setdefault(
                doc_id,
                {"chapter_count": 0, "total_chars": 0},
            )
            agg[doc_id]["chapter_count"] += 1
            agg[doc_id]["total_chars"] += int(r.get("char_count", 0))
    except Exception as e:
        # Milvus 不可达时退化：仅用 MySQL 字段（chapter_count 可能为 0）
        logger.exception(
            "[mineru_rag] Milvus aggregate failed (non-fatal); eid=%d", eid,
        )
        # 运维通知：Milvus 聚合失败（uid 由调用方 with_tenant_context 的
        # contextvar 提供，缺失则仅 critical 日志）
        await areport_service_error("milvus", "aggregate_chapters", e, eid=eid)

    # 3) 合并：MySQL 权威（category_id / document_title），Milvus 仅贡献数值
    out: list[DocumentSummary] = []
    for m in sorted(meta_list, key=lambda x: x.document_title or ""):
        d = agg.get(m.document_id, {})
        out.append(
            DocumentSummary(
                document_id=m.document_id,
                document_title=m.document_title or "",
                chapter_count=int(d.get("chapter_count", 0)),
                total_chars=int(d.get("total_chars", 0)),
                # 对外契约：None=未分类；-1 仅 Milvus 内部哨兵，不出 HTTP 层（见 DocumentSummary 注释）
                category_id=m.category_id,
            )
        )
    return out


async def adelete_document(
    document_id: int,
    *,
    enterprise_id: int,
):
    """级联删 chapter + sentence + 磁盘 raw_files + Redis dedup key + MySQL 元信息。

    v2：enterprise_id 必传，所有 Milvus 操作叠加 eid filter 防跨租户误删；
    MySQL 元信息 fire-and-forget 删除。
    """
    from app.agent.rag.schemas import DeleteStats

    eid = _require_enterprise_id(enterprise_id)
    client = await get_async_milvus_client()
    doc_id = int(document_id)

    # 叠加 eid filter：跨租户访问返 0 行（与 list / fetch 一致，防存在性泄露）
    eid_filter = f"enterprise_id == {eid}"

    chapters_before = await repo.aquery_chapters_by_document(
        client, doc_id, filter_expr=eid_filter,
    )
    deleted_chapters = len(chapters_before)

    sentences_before = await client.query(
        collection_name=settings.mineru_rag_sentence_coll,
        filter=f"document_id == {doc_id} and {eid_filter}",
        output_fields=["document_id"],
    )
    deleted_sentences = len(sentences_before)

    # 先从 meta 取 content_sha256 精确清 dedup key（meta 随 cleanup_document 一起丢）
    meta = raw_files.read_meta(doc_id)
    content_sha256 = (meta or {}).get("content_sha256")

    await repo.adelete_sentences_by_document(client, doc_id, filter_expr=eid_filter)
    await repo.adelete_chapters_by_document(client, doc_id, filter_expr=eid_filter)
    raw_files.cleanup_document(doc_id)
    await _adelete_dedup_key(doc_id, content_sha256, enterprise_id=eid)

    # fire-and-forget MySQL 元信息删除（同 eid 保险，FK ondelete=SET NULL 兜底）
    try:
        from sqlalchemy import delete as _sql_delete
        from app.agent.rag.mineru_rag.models import MineruDocument
        from app.db.mysql.session import async_session_factory
        from sqlalchemy import and_

        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    _sql_delete(MineruDocument).where(
                        and_(
                            MineruDocument.enterprise_id == eid,
                            MineruDocument.document_id == doc_id,
                        )
                    )
                )
    except Exception:
        logger.exception(
            "[mineru_rag] delete document meta failed (non-fatal): eid=%d did=%d",
            eid, doc_id,
        )

    logger.info(
        "[mineru_rag] deleted eid=%d doc_id=%d chapters=%d sentences=%d",
        eid, doc_id, deleted_chapters, deleted_sentences,
    )
    return DeleteStats(
        document_id=doc_id,
        deleted_chapters=deleted_chapters,
        deleted_sentences=deleted_sentences,
    )


async def _adelete_dedup_key(
    doc_id: int,
    content_sha256: str | None,
    *,
    enterprise_id: int | None = None,
) -> None:
    """清 Redis dedup key（双形态）：优先按 sha256 精确删，缺失时扫描 fallback。

    dedup key 双形态（get_dedup_document_id 优先命中 per-eid，miss 回退 legacy）：
    - per-eid：mineru:dedup:{enterprise_id}:{content_sha256} → document_id（现行）
    - legacy：mineru:dedup:{content_sha256} → document_id（旧命名，自动迁移兼容）
    enterprise_id 已知时两形态一次 delete 清掉——只删 legacy 会让 per-eid key
    残留 30 天 TTL，导致删除文档后立即重传同文件 dedup 幽灵命中（already_ingested=True）。

    DELETE 文档不清此 key 会导致重传同文件时幂等命中，文档「删了传不回去」。
    """
    from app.db.redis.clients import str_redis_client

    try:
        if content_sha256:
            keys = [f"mineru:dedup:{content_sha256}"]
            if enterprise_id is not None:
                keys.insert(0, f"mineru:dedup:{enterprise_id}:{content_sha256}")
            await str_redis_client.delete(*keys)
            return
        # meta 丢失（文件已被清/损坏）：扫描所有 dedup key，值匹配 doc_id 的删除
        async for k in str_redis_client.scan_iter(match="mineru:dedup:*"):
            v = await str_redis_client.get(k)
            if v is not None:
                try:
                    if int(v) == doc_id:
                        await str_redis_client.delete(k)
                except (ValueError, TypeError):
                    continue
    except Exception:
        logger.exception("[mineru_rag] delete dedup key failed: doc_id=%d", doc_id)


async def adelete_documents(
    document_ids: list[int],
    *,
    enterprise_id: int,
):
    """批量删；单项失败不中断。v2：enterprise_id 透传给 adelete_document。"""
    from app.agent.rag.schemas import DeleteStats

    results = []
    for doc_id in document_ids:
        try:
            results.append(
                await adelete_document(doc_id, enterprise_id=enterprise_id)
            )
        except Exception:
            logger.exception(
                "[mineru_rag] delete failed: eid=%d doc_id=%s",
                enterprise_id, doc_id,
            )
            results.append(
                DeleteStats(
                    document_id=int(doc_id),
                    deleted_chapters=0,
                    deleted_sentences=0,
                )
            )
    return results


# ==========================================
# v3 工作空间（Workspace）：folder + visibility + export + markdown preview
# ==========================================
async def acreate_category_workspace(
    *,
    enterprise_id: int,
    name: str,
    description: Optional[str] = None,
    sort_order: int = 0,
    visibility: str = "private",
    owner_user_id: Optional[int] = None,
    created_by_user_id: Optional[int] = None,
    explicit_owner_none: bool = False,
    code: Optional[str] = None,
    max_retries: int = 3,
):
    """新建分类的业务封装：code 缺省时自动生成 cat_<8位hex>，IntegrityError 兜底重试。

    生成策略：`cat_<uuid4().hex[:8]>`（如 cat_a1b2c3d4）。
    - 符合 schema 正则 ^[a-z][a-z0-9_]{1,31}$
    - 碰撞概率 1/43亿；DB UQ (eid, code) + 重试 max_retries 次兜底

    IntegrityError 分流：
    - 同企业 name 冲突（ux_mineru_cat_eid_name）→ 直接抛（重试无意义，路由翻 409）
    - code 显式传入冲突 → 直接抛（保持原 409 语义，向后兼容 embed 调用方）
    - 自动生成的 code 极小概率冲突 → 重试
    """
    import uuid

    eid = _require_enterprise_id(enterprise_id)
    last_err: Optional[IntegrityError] = None
    for _ in range(max_retries):
        candidate_code = code if code else f"cat_{uuid.uuid4().hex[:8]}"
        try:
            return await repo_mysql.acreate_category(
                enterprise_id=eid,
                code=candidate_code,
                name=name,
                description=description,
                sort_order=sort_order,
                created_by_user_id=created_by_user_id,
                visibility=visibility,
                owner_user_id=owner_user_id,
                explicit_owner_none=explicit_owner_none,
            )
        except IntegrityError as e:
            msg = str(e.orig) if e.orig else str(e)
            if "ux_mineru_cat_eid_name" in msg:
                # 同名冲突：换 code 重试无意义，直接抛给路由翻 409
                raise
            if code:
                # 显式传入 code 冲突 → 直接抛（保持旧行为）
                raise
            last_err = e  # 自动生成的 code 极小概率冲突，重试
    assert last_err is not None  # 重试耗尽；type-narrowing
    raise last_err


async def alist_categories_workspace(
    *,
    enterprise_id: int,
    user_id: int,
) -> list:
    """工作空间列表：返回 MineruCategoryOut 列表，含 document_count。

    visibility 过滤：public OR owner==user_id。
    document_count 通过 acount_documents_group_by_category 一次性聚合（避免 N+1）。

    末尾条件注入虚拟「未分类」条目（category_id IS NULL 文档的 UI 入口）：
    - 仅当 uncategorized_count > 0 时注入
    - id=0 / code='uncategorized' / is_virtual=True 是 sentinel
    - 注入失败仅 WARN，不阻塞主分类列表（异常隔离）
    """
    from app.agent.rag.schemas import MineruCategoryOut

    eid = _require_enterprise_id(enterprise_id)
    cats = await repo_mysql.alist_categories(
        enterprise_id=eid, user_id=user_id, include_invisible=False,
    )
    count_map = await repo_mysql.acount_documents_group_by_category(
        enterprise_id=eid,
    )
    out: list[MineruCategoryOut] = []
    for c in cats:
        out.append(
            MineruCategoryOut(
                id=c.id,
                code=c.code,
                name=c.name,
                description=c.description,
                sort_order=c.sort_order,
                visibility=c.visibility,
                owner_user_id=c.owner_user_id,
                document_count=count_map.get(c.id, 0),
                created_at=_fmt_dt(c.created_at),
                updated_at=_fmt_dt(c.updated_at),
            )
        )

    # 虚拟「未分类」条目注入（异常隔离：失败仅 WARN 不抛）
    try:
        uncategorized_count = await repo_mysql.acount_uncategorized_documents(
            enterprise_id=eid,
        )
        if uncategorized_count > 0:
            out.append(
                MineruCategoryOut(
                    id=0,
                    code="uncategorized",
                    name="未分类",
                    description="未归类到任何知识库的文档",
                    sort_order=9999,
                    visibility="public",
                    owner_user_id=None,
                    document_count=uncategorized_count,
                    created_at=None,
                    updated_at=None,
                    is_virtual=True,
                )
            )
    except Exception:
        logger.warning(
            "[mineru_rag] inject virtual uncategorized category failed eid=%s",
            eid,
            exc_info=True,
        )

    return out


async def alist_folders_workspace(
    *,
    enterprise_id: int,
    category_id: int,
    parent_folder_id: Optional[int],
    user_id: int,
) -> list:
    """工作空间文件夹列表：返回 MineruFolderOut 列表，含 document_count。

    parent_folder_id=None 表示拉知识库根目录下的文件夹（业务层 1 层嵌套约束）。
    """
    from app.agent.rag.schemas import MineruFolderOut

    eid = _require_enterprise_id(enterprise_id)
    # 校验 category 属于当前 eid（跨租户 = NotFound）
    cat = await repo_mysql.aget_category(enterprise_id=eid, category_id=category_id)
    if cat is None:
        raise _CategoryNotFoundError(category_id)

    # 校验 category 自身可见性（folder 继承 category，看不到 category 自然看不到 folder）
    if cat.visibility != "public" and cat.owner_user_id != user_id:
        raise _CategoryNotFoundError(category_id)

    folders = await repo_mysql.alist_folders(
        enterprise_id=eid,
        category_id=category_id,
        parent_folder_id=parent_folder_id,
        user_id=user_id,
        include_invisible=False,
    )
    count_map = await repo_mysql.acount_documents_group_by_folder(
        enterprise_id=eid, category_id=category_id,
    )
    out: list[MineruFolderOut] = []
    for f in folders:
        out.append(
            MineruFolderOut(
                id=f.id,
                category_id=f.category_id,
                parent_folder_id=f.parent_folder_id,
                name=f.name,
                sort_order=f.sort_order,
                visibility=f.visibility,
                owner_user_id=f.owner_user_id,
                document_count=count_map.get(f.id, 0),
                created_at=_fmt_dt(f.created_at),
                updated_at=_fmt_dt(f.updated_at),
            )
        )
    return out


async def alist_documents_workspace(
    *,
    enterprise_id: int,
    category_id: Optional[int] = None,
    folder_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> list:
    """工作空间文档列表：返 DocumentSummary 列表。

    可选过滤维度（按业务场景组合）：
    - 知识库根：category_id=X, folder_id=None → 返 cat=X 且 folder IS NULL
    - 文件夹内：category_id=X, folder_id=Y → 返 folder=Y（cat 由 folder 校验）
    - 全局：category_id=None, folder_id=None → 返当前用户可见的全部文档

    visibility 过滤：public OR owner==user_id（user_id=None 时不过滤，service 内部用）。
    """
    from app.agent.rag.schemas import DocumentSummary

    eid = _require_enterprise_id(enterprise_id)

    # folder_id 非 None：先校验 folder 属于当前 eid（跨租户 = NotFound）；
    # 同时强制 folder.category_id 与 caller 传入的 category_id 一致
    resolved_category_id = category_id
    if folder_id is not None:
        folder = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
        if folder is None:
            raise _FolderNotFoundError(folder_id)
        if category_id is not None and folder.category_id != category_id:
            raise ValueError(
                f"folder {folder_id} belongs to category {folder.category_id}, "
                f"not {category_id}"
            )
        resolved_category_id = folder.category_id

    docs = await repo_mysql.alist_documents(
        enterprise_id=eid,
        category_id=resolved_category_id,
        folder_id=folder_id,
        user_id=user_id,
        include_invisible=False,
        # 工作空间根目录视图（folder_id=None）显式排除子文件夹文档，
        # 防止「知识库根列表混入已归到文件夹的文档」双显 bug。
        # folder_id 非 None 时 root_only 不生效（folder_id 优先）。
        root_only=(folder_id is None),
    )
    out: list[DocumentSummary] = []
    for d in docs:
        out.append(
            DocumentSummary(
                document_id=d.document_id,
                document_title=d.document_title,
                chapter_count=d.chapter_count,
                total_chars=d.size_bytes or 0,
                category_id=d.category_id if d.category_id is not None else None,
                category_name=None,  # list 接口后续 join；此处留空
                folder_id=d.folder_id,
                folder_name=None,
                visibility=d.visibility,
                owner_user_id=d.owner_user_id,
            )
        )
    return out


# ==========================================
# 工作空间异常（业务级，caller 翻 HTTP）
# ==========================================
class _CategoryNotFoundError(Exception):
    """分类不存在或跨租户。"""
    def __init__(self, category_id: int):
        super().__init__(f"category not found: id={category_id}")
        self.category_id = category_id


class _FolderNotFoundError(Exception):
    """文件夹不存在或跨租户。"""
    def __init__(self, folder_id: int):
        super().__init__(f"folder not found: id={folder_id}")
        self.folder_id = folder_id


class _FolderNestingError(ValueError):
    """文件夹嵌套超过 1 层。"""


class _FolderParentMismatchError(ValueError):
    """父文件夹不属于目标知识库。"""


def _fmt_dt(dt) -> Optional[str]:
    """datetime → ISO 字符串（None safe；用 attach_bj_tz 注入 +08:00）。"""
    if dt is None:
        return None
    from app.core.time import attach_bj_tz
    return attach_bj_tz(dt).isoformat()


# ==========================================
# Folder CRUD service
# ==========================================
async def acreate_folder_workspace(
    *,
    enterprise_id: int,
    category_id: int,
    name: str,
    parent_folder_id: Optional[int] = None,
    sort_order: int = 0,
    owner_user_id: Optional[int] = None,
    created_by_user_id: Optional[int] = None,
):
    """新建文件夹；强制 1 层嵌套 + parent 必须属于同 category + visibility 继承父 category。

    业务校验：
    1. category 属于当前 eid（NotFound）
    2. parent_folder_id 非 None 时：parent 属于同 eid + 同 category + parent.parent_folder_id IS NULL
    3. visibility 强制 = cat.visibility；owner_user_id 强制 = cat.owner_user_id（继承语义）
       body 里传 visibility 会被忽略（schema 已不接受此字段）
    """
    from app.agent.rag.schemas import MineruFolderOut

    eid = _require_enterprise_id(enterprise_id)

    cat = await repo_mysql.aget_category(enterprise_id=eid, category_id=category_id)
    if cat is None:
        raise _CategoryNotFoundError(category_id)

    if parent_folder_id is not None:
        parent = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=parent_folder_id)
        if parent is None:
            raise _FolderNotFoundError(parent_folder_id)
        if parent.category_id != category_id:
            raise _FolderParentMismatchError(
                f"parent folder {parent_folder_id} belongs to category "
                f"{parent.category_id}, not {category_id}"
            )
        if parent.parent_folder_id is not None:
            raise _FolderNestingError(
                f"parent folder {parent_folder_id} is itself a subfolder; "
                "max nesting depth is 1"
            )

    # 同目录同名检查（MySQL UNIQUE 中 NULL parent_folder_id 视为不冲突，需业务层兜底）
    existing_folders = await repo_mysql.alist_folders(
        enterprise_id=eid,
        category_id=category_id,
        parent_folder_id=parent_folder_id,
        include_invisible=True,
    )
    for f in existing_folders:
        if f.name == name:
            raise ValueError(
                f"folder name {name!r} already exists in this location"
            )

    try:
        folder = await repo_mysql.acreate_folder(
            enterprise_id=eid,
            category_id=category_id,
            name=name,
            parent_folder_id=parent_folder_id,
            sort_order=sort_order,
            visibility=cat.visibility,  # 继承父 category
            owner_user_id=cat.owner_user_id,  # 继承父 category
            created_by_user_id=created_by_user_id,
        )
    except IntegrityError as e:
        # 同 (eid, cat, parent, name) 已存在 → 409
        raise ValueError(
            f"folder name {name!r} already exists in this location"
        ) from e

    return MineruFolderOut(
        id=folder.id,
        category_id=folder.category_id,
        parent_folder_id=folder.parent_folder_id,
        name=folder.name,
        sort_order=folder.sort_order,
        visibility=folder.visibility,
        owner_user_id=folder.owner_user_id,
        document_count=0,
        created_at=_fmt_dt(folder.created_at),
        updated_at=_fmt_dt(folder.updated_at),
    )


async def aget_folder_workspace(
    *,
    enterprise_id: int,
    folder_id: int,
):
    """取文件夹详情；跨租户抛 _FolderNotFoundError。"""
    from app.agent.rag.schemas import MineruFolderOut

    eid = _require_enterprise_id(enterprise_id)
    f = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
    if f is None:
        raise _FolderNotFoundError(folder_id)
    count_map = await repo_mysql.acount_documents_group_by_folder(
        enterprise_id=eid, category_id=f.category_id,
    )
    return MineruFolderOut(
        id=f.id,
        category_id=f.category_id,
        parent_folder_id=f.parent_folder_id,
        name=f.name,
        sort_order=f.sort_order,
        visibility=f.visibility,
        owner_user_id=f.owner_user_id,
        document_count=count_map.get(f.id, 0),
        created_at=_fmt_dt(f.created_at),
        updated_at=_fmt_dt(f.updated_at),
    )


async def aupdate_folder_workspace(
    *,
    enterprise_id: int,
    folder_id: int,
    **fields,
):
    """更新文件夹（name / sort_order / visibility）；跨租户抛 _FolderNotFoundError。"""
    from app.agent.rag.schemas import MineruFolderOut

    eid = _require_enterprise_id(enterprise_id)
    existing = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
    if existing is None:
        raise _FolderNotFoundError(folder_id)
    try:
        rowcount = await repo_mysql.aupdate_folder(
            enterprise_id=eid, folder_id=folder_id, **fields,
        )
    except IntegrityError as e:
        raise ValueError(
            f"folder name conflict for {fields.get('name')!r}"
        ) from e
    if rowcount == 0:
        # 字段无变化也算成功（返当前状态）
        pass
    return await aget_folder_workspace(
        enterprise_id=eid, folder_id=folder_id,
    )


async def acascade_folder_visibility_on_category_update(
    *,
    enterprise_id: int,
    category_id: int,
    new_visibility: str,
    new_owner_user_id: Optional[int] = None,
) -> int:
    """PATCH category 改 visibility 时同步 cascade 所有子 folder。

    业务约束：folder.visibility 始终等于父 category.visibility（继承语义）。
    本函数在 PATCH /categories/{id} 改 visibility 后调用，UPDATE 所有
    mineru_folders WHERE category_id = X AND enterprise_id = E。

    Args:
        new_owner_user_id: 可选，同时同步 owner_user_id（用于 owner 改变场景）；
            None 时不动 owner_user_id 字段。

    Returns:
        UPDATE 影响的行数（含未变更的，因为 SQL UPDATE 不区分）
    """
    eid = _require_enterprise_id(enterprise_id)
    # 直接走 SQL（无需走 repository 复杂逻辑）
    from sqlalchemy import text
    from app.db.mysql.session import async_session_factory

    async with async_session_factory() as s:
        async with s.begin():
            if new_owner_user_id is not None:
                result = await s.execute(
                    text(
                        "UPDATE mineru_folders "
                        "SET visibility = :v, owner_user_id = :o, updated_at = NOW() "
                        "WHERE enterprise_id = :e AND category_id = :c"
                    ),
                    {"v": new_visibility, "o": new_owner_user_id, "e": eid, "c": category_id},
                )
            else:
                result = await s.execute(
                    text(
                        "UPDATE mineru_folders "
                        "SET visibility = :v, updated_at = NOW() "
                        "WHERE enterprise_id = :e AND category_id = :c"
                    ),
                    {"v": new_visibility, "e": eid, "c": category_id},
                )
            return int(result.rowcount or 0)


async def adelete_folder_workspace(
    *,
    enterprise_id: int,
    folder_id: int,
) -> dict:
    """删除文件夹；返 {deleted: bool, folder_id, affected_documents}。

    ON DELETE CASCADE 自动级联删子文件夹（虽然业务层只允许 1 层，但 schema 层 CASCADE 兜底）。
    旗下文档（含子文件夹下）folder_id + category_id 置 NULL，归「未分类」
    （DAO 单事务完成，统计口径含子文件夹文档）。
    """
    eid = _require_enterprise_id(enterprise_id)
    existing = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
    if existing is None:
        raise _FolderNotFoundError(folder_id)

    rowcount, affected_documents = await repo_mysql.adelete_folder(
        enterprise_id=eid, folder_id=folder_id,
    )
    return {
        "deleted": rowcount > 0,
        "folder_id": folder_id,
        "affected_documents": affected_documents,
    }


# ==========================================
# 文档移动（folder + category）
# ==========================================
async def amove_document(
    *,
    enterprise_id: int,
    document_id: int,
    folder_id: Optional[int],
    target_category_id: int,
) -> dict:
    """移动文档到指定文件夹（或知识库根）。

    业务校验：
    1. 文档属于当前 eid（NotFound）
    2. folder_id 非 None 时：folder 属于当前 eid + folder.category_id == target_category_id

    返 {updated: bool, document_id, folder_id, category_id}
    """
    eid = _require_enterprise_id(enterprise_id)

    doc = await repo_mysql.aget_document(enterprise_id=eid, document_id=document_id)
    if doc is None:
        raise _DocumentNotFoundError(document_id)

    if folder_id is not None:
        folder = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
        if folder is None:
            raise _FolderNotFoundError(folder_id)
        if folder.category_id != target_category_id:
            raise ValueError(
                f"folder {folder_id} belongs to category {folder.category_id}, "
                f"not target_category_id {target_category_id}"
            )

    rowcount = await repo_mysql.aupdate_document_folder(
        enterprise_id=eid,
        document_id=document_id,
        folder_id=folder_id,
        category_id=target_category_id,
    )
    return {
        "updated": rowcount > 0,
        "document_id": document_id,
        "folder_id": folder_id,
        "category_id": target_category_id,
    }


async def amove_folder(
    *,
    enterprise_id: int,
    folder_id: int,
    target_category_id: int,
) -> dict:
    """移动文件夹到目标分类根层；级联子文件夹 + 旗下文档的 category_id。

    业务校验：
    1. 文件夹属于当前 eid（NotFound；跨租户同 404）
    2. 同分类幂等（parent 恒为根层，无位置可变）→ updated=False
    3. 目标分类属于当前 eid（ValueError → 400）
    4. 目标根层同名预检（MySQL UNIQUE 中 NULL parent_folder_id 视为不冲突，
       必须业务层兜底；子文件夹 parent=本文件夹 id 在目标分类唯一，不会撞名）

    自身 + 子文件夹的 visibility/owner_user_id 级联继承目标分类（继承语义）。

    返 {updated: bool, folder_id, target_category_id}
    """
    eid = _require_enterprise_id(enterprise_id)

    folder = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
    if folder is None:
        raise _FolderNotFoundError(folder_id)

    if folder.category_id == target_category_id:
        return {
            "updated": False,
            "folder_id": folder_id,
            "target_category_id": target_category_id,
        }

    cat = await repo_mysql.aget_category(
        enterprise_id=eid, category_id=target_category_id,
    )
    if cat is None:
        raise ValueError(f"target category {target_category_id} not found")

    # 同名预检：目标分类根层（parent IS NULL）
    root_folders = await repo_mysql.alist_folders(
        enterprise_id=eid,
        category_id=target_category_id,
        parent_folder_id=None,
        include_invisible=True,
    )
    for f in root_folders:
        if f.name == folder.name:
            raise ValueError(
                f"folder name {folder.name!r} already exists in target "
                "category root"
            )

    rowcount = await repo_mysql.amove_folder_to_category_root(
        enterprise_id=eid,
        folder_id=folder_id,
        target_category_id=target_category_id,
        target_visibility=cat.visibility,
        target_owner_user_id=cat.owner_user_id,
    )
    if rowcount == 0:
        # 预检通过但 UPDATE 未命中：并发删除
        raise _FolderNotFoundError(folder_id)
    return {
        "updated": True,
        "folder_id": folder_id,
        "target_category_id": target_category_id,
    }


async def amove_documents_batch(
    *,
    enterprise_id: int,
    document_ids: list[int],
    folder_id: Optional[int],
    target_category_id: int,
) -> dict:
    """批量移动文档；返 BatchCategoryResult {updated, failed, updated_count, failed_count}。"""
    eid = _require_enterprise_id(enterprise_id)

    if folder_id is not None:
        folder = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
        if folder is None:
            raise _FolderNotFoundError(folder_id)
        if folder.category_id != target_category_id:
            raise ValueError(
                f"folder {folder_id} belongs to category {folder.category_id}, "
                f"not target_category_id {target_category_id}"
            )

    unique_ids = list(dict.fromkeys(int(i) for i in document_ids if i > 0))
    updated: list[int] = []
    failed: list[dict] = []

    # 批量 update 一次，再回查哪些 id 实际命中
    rowcount = await repo_mysql.aupdate_documents_folder_batch(
        enterprise_id=eid,
        document_ids=unique_ids,
        folder_id=folder_id,
        category_id=target_category_id,
    )
    if rowcount == len(unique_ids):
        updated = unique_ids
    else:
        # 部分命中：逐个查
        for did in unique_ids:
            doc = await repo_mysql.aget_document(enterprise_id=eid, document_id=did)
            if doc is None:
                failed.append({"document_id": did, "reason": "not_found"})
            elif doc.folder_id == folder_id and doc.category_id == target_category_id:
                updated.append(did)
            else:
                failed.append({"document_id": did, "reason": "update_missed"})

    return {
        "updated": updated,
        "failed": failed,
        "updated_count": len(updated),
        "failed_count": len(failed),
    }


class _DocumentNotFoundError(Exception):
    """文档不存在或跨租户。"""
    def __init__(self, document_id: int):
        super().__init__(f"document not found: id={document_id}")
        self.document_id = document_id


# ==========================================
# 导出 zip（流式，避免 OOM）
# ==========================================
EXPORT_DOCUMENT_LIMIT = 100
"""单次导出文档数上限；超过 caller 应返 400 提示用户分批。"""


async def alist_documents_for_export_workspace(
    *,
    enterprise_id: int,
    category_id: Optional[int] = None,
    folder_id: Optional[int] = None,
) -> list:
    """拉导出用的文档列表；上限 EXPORT_DOCUMENT_LIMIT，超过抛 ValueError。

    导出前 caller 必须先校验 category / folder 权限（跨租户 = NotFound）。
    """
    eid = _require_enterprise_id(enterprise_id)
    docs = await repo_mysql.alist_documents_for_export(
        enterprise_id=eid,
        category_id=category_id,
        folder_id=folder_id,
        limit=EXPORT_DOCUMENT_LIMIT + 1,  # 多拉一条用于判断超限
    )
    if len(docs) > EXPORT_DOCUMENT_LIMIT:
        raise ValueError(
            f"export limit exceeded: {len(docs)} > {EXPORT_DOCUMENT_LIMIT}; "
            "please export by folder"
        )
    return docs


def _iter_export_zip(docs: list, manifest_extra: dict):
    """同步生成器：逐文档读原文件 + 写 zip stream。

    由 aexport_*_zip_stream 包装为 async generator（asyncio.to_thread 友好）。
    zip 用 zipfile.ZipFile(StringIO/BytesIO) 写，但流式响应更适合 StreamingResponse。

    实现策略：用 zipfile.ZIP_DEFLATED + 逐文件 write；通过 BytesIO 缓冲
    （单文档原文件通常 < 50MB；超 100 文档已在 service 层拒绝）。
    """
    import io
    import zipfile as zf

    buf = io.BytesIO()
    with zf.ZipFile(buf, "w", zf.ZIP_DEFLATED) as zipf:
        # manifest 顶层
        manifest = {
            "exported_at": _fmt_dt(now_bj_naive()),
            "documents": [],
            **manifest_extra,
        }
        for d in docs:
            entry: dict = {
                "document_id": d.document_id,
                "document_title": d.document_title,
                "category_id": d.category_id,
                "folder_id": d.folder_id,
                "original_filename": d.original_filename,
                "size_bytes": d.size_bytes,
                "content_sha256": d.content_sha256,
                "mime_type": d.mime_type,
                "chapter_count": d.chapter_count,
                "visibility": d.visibility,
            }
            manifest["documents"].append(entry)

            # 原文件
            orig = raw_files.read_original(d.document_id)
            if orig is not None:
                path, _meta = orig
                try:
                    file_bytes = path.read_bytes()
                    # dir name 用 document_title（清掉路径分隔符）
                    safe_title = _sanitize_zip_path(d.document_title)
                    ext = path.suffix or ""
                    zip_name = f"{safe_title}/{safe_title}{ext}"
                    zipf.writestr(zip_name, file_bytes)
                    entry["zip_path"] = zip_name
                except Exception as e:
                    logger.exception(
                        "[export] read original failed: doc_id=%d", d.document_id,
                    )
                    entry["error"] = f"read_original_failed: {e}"

            # meta.json（独立条目）
            meta = raw_files.read_meta(d.document_id)
            if meta is not None:
                safe_title = _sanitize_zip_path(d.document_title)
                meta_name = f"{safe_title}/meta.json"
                zipf.writestr(
                    meta_name,
                    json.dumps(meta, ensure_ascii=False, indent=2),
                )

        zipf.writestr(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2),
        )

    buf.seek(0)
    while True:
        chunk = buf.read(64 * 1024)
        if not chunk:
            break
        yield chunk


def _sanitize_zip_path(name: str) -> str:
    """清洗 zip 路径：去路径分隔符 + Windows 非法字符。"""
    if not name:
        return "untitled"
    out = name.replace("/", "_").replace("\\", "_").replace(":", "_")
    out = out.replace("*", "_").replace("?", "_").replace('"', "_")
    out = out.replace("<", "_").replace(">", "_").replace("|", "_")
    return out.strip().rstrip(".") or "untitled"


async def aexport_category_zip_stream(
    *,
    enterprise_id: int,
    category_id: int,
):
    """导出整个知识库（最多 100 文档）的 zip 流。

    先校验 category 属于当前 eid（跨租户 = NotFound），再拉文档列表。
    返回 async generator + 文档数（用于响应头）。
    """
    eid = _require_enterprise_id(enterprise_id)
    cat = await repo_mysql.aget_category(enterprise_id=eid, category_id=category_id)
    if cat is None:
        raise _CategoryNotFoundError(category_id)
    docs = await alist_documents_for_export_workspace(
        enterprise_id=eid, category_id=category_id,
    )
    manifest_extra = {
        "category": {
            "id": cat.id,
            "code": cat.code,
            "name": cat.name,
            "visibility": cat.visibility,
        },
    }
    # 同步 generator 转 async via asyncio.to_thread 分片
    import asyncio as _aio
    loop = _aio.get_running_loop()

    async def _agen():
        for chunk in await loop.run_in_executor(
            None, lambda: list(_iter_export_zip(docs, manifest_extra))
        ):
            yield chunk

    return _agen(), len(docs), cat.name


async def aexport_folder_zip_stream(
    *,
    enterprise_id: int,
    folder_id: int,
):
    """导出文件夹内文档（最多 100）的 zip 流。"""
    eid = _require_enterprise_id(enterprise_id)
    folder = await repo_mysql.aget_folder(enterprise_id=eid, folder_id=folder_id)
    if folder is None:
        raise _FolderNotFoundError(folder_id)
    docs = await alist_documents_for_export_workspace(
        enterprise_id=eid, folder_id=folder_id,
    )
    manifest_extra = {
        "folder": {
            "id": folder.id,
            "category_id": folder.category_id,
            "name": folder.name,
            "parent_folder_id": folder.parent_folder_id,
            "visibility": folder.visibility,
        },
    }
    import asyncio as _aio
    loop = _aio.get_running_loop()

    async def _agen():
        for chunk in await loop.run_in_executor(
            None, lambda: list(_iter_export_zip(docs, manifest_extra))
        ):
            yield chunk

    return _agen(), len(docs), folder.name


# ==========================================
# Markdown 预览（从 Milvus chapter 拼接）
# ==========================================
async def aget_document_markdown(
    *,
    enterprise_id: int,
    document_id: int,
):
    """返回文档 markdown。

    v4 主路径：从 `raw_files/{document_id}/document.md` 直读（MinerU 输出原貌，
    保留表格 HTML / 图片行内位置）。
    Fallback：旧文档未落盘 .md → Milvus chapter 重建（带 WARN；失真但不阻塞）。

    跨租户 = NotFound（先查 MySQL）。
    Milvus 不可达（仅 fallback 路径触发）抛 RuntimeError（caller 翻 503）。

    返回的 markdown 中图片引用已重写为绝对 HTTP 路径
    （`/v1/mineru_rag/images/{doc_id}/{sha}`），前端可直接渲染。
    """
    from app.agent.rag.schemas import DocumentMarkdownResponse

    eid = _require_enterprise_id(enterprise_id)

    # 跨租户校验：先查 MySQL（避免后续读盘 / Milvus filter 漏网）
    doc = await repo_mysql.aget_document(enterprise_id=eid, document_id=document_id)
    if doc is None:
        raise _DocumentNotFoundError(document_id)

    # 主路径：直读落盘 .md
    md_text = raw_files.read_markdown(document_id)

    chapter_count = doc.chapter_count

    # Fallback：旧文档无 .md 落盘 → Milvus 重建（WARN；失真但不阻塞预览）
    if md_text is None:
        logger.warning(
            "[mineru_rag] markdown file missing doc_id=%d, fallback to Milvus rebuild",
            document_id,
        )
        md_text, milvus_chapter_count = await _rebuild_markdown_from_milvus(
            eid=eid, document_id=document_id,
        )
        if milvus_chapter_count is not None:
            chapter_count = milvus_chapter_count

    # 图片相对路径 → base64 data URL（绕过 <img> 不带 Authorization 的浏览器限制）
    rewritten = _inline_image_refs_as_data_urls(
        markdown=md_text or "", document_id=document_id,
    )

    return DocumentMarkdownResponse(
        document_id=document_id,
        document_title=doc.document_title,
        markdown=rewritten,
        chapter_count=chapter_count,
    )


async def _rebuild_markdown_from_milvus(
    *,
    eid: int,
    document_id: int,
) -> tuple[str, int | None]:
    """从 Milvus chapter_collection 重建 markdown（fallback 路径）。

    返回 (markdown, chapter_count)；chapter_count 为 None 表示空文档（无 chapter）。
    Milvus 不可达抛 RuntimeError（caller 翻 503）。
    """
    try:
        client = await get_async_milvus_client()
    except Exception as e:
        raise RuntimeError(f"milvus unavailable: {e}") from e

    filter_expr = f"enterprise_id == {eid} and document_id == {int(document_id)}"
    chapters = await repo.aquery_chapters_by_document(
        client, int(document_id), filter_expr=filter_expr,
    )
    if not chapters:
        return "", None

    chapters_sorted = sorted(chapters, key=lambda c: int(c.get("chapter_id", 0)))
    parts: list[str] = []
    for ch in chapters_sorted:
        title = ch.get("chapter_title", "")
        text = ch.get("chapter_text", "")
        if title:
            parts.append(f"## {title}\n")
        if text:
            parts.append(text)
        parts.append("")  # 章节间空行

    return "\n".join(parts).strip(), len(chapters_sorted)


# MinerU .md 内图片引用：`images/{sha}.{ext}`
# 通用路径片段匹配：同时覆盖 markdown `![](images/x.jpg)` 与 HTML `<img src="images/x.jpg">`
# negative lookbehind (?<![\w./:]) 收紧匹配：images/ 前面不能是 word char / 点 / 斜杠 / 冒号
# → 排除 `https://example.com/images/abc.jpg`（前面是 `.`）与 `/abs/path/images/abc.jpg`（前面是 `/`）
# 仅匹配相对路径（![](images/...) / <img src="images/..."> / 字符串起始）
_IMAGE_REL_PATH_PATTERN = re.compile(
    r'(?<![\w./:])images/(?P<sha>[^\s)/]+\.(?:jpg|jpeg|png|gif|webp|bmp))',
    re.IGNORECASE,
)

# 单图大小告警阈值（MinerU 典型 < 200KB；超 1MB 视为异常）
_LARGE_IMAGE_WARN_BYTES = 1 * 1024 * 1024
# 单文档图数告警阈值（响应体可能偏大；超 50 张后续可考虑分页）
_MANY_IMAGES_WARN_COUNT = 50


def _inline_image_refs_as_data_urls(*, markdown: str, document_id: int) -> str:
    """把 MinerU .md 中的相对图片引用 `images/{sha}.{ext}` 替换为 base64 data URL。

    `![](images/abc.jpg)` → `![](data:image/jpeg;base64,...)`
    `<img src="images/abc.jpg">` → `<img src="data:image/jpeg;base64,...">`

    图片文件缺失 / IO 错误 → 保留原引用（浏览器显示 broken icon，不阻塞整文档渲染）。
    MIME 固定 image/jpeg：MinerU pipeline 统一输出 jpg（见 raw_files.save_images 注释）。

    为何不用 HTTP URL：`<img>` 标签绕过 axios 拦截器，浏览器请求不带 Authorization →
    后端 CurrentUser 鉴权 401 → 图片裂图。data URL 不走 HTTP 鉴权链路，彻底绕过此限制。
    """
    missing_count = 0
    large_count = 0
    matched_count = 0

    def _sub(m: "re.Match[str]") -> str:
        nonlocal missing_count, large_count, matched_count
        sha_with_ext = m.group("sha")
        sha = os.path.splitext(sha_with_ext)[0]
        matched_count += 1
        try:
            path = raw_files.read_image(document_id, sha)
        except Exception:
            logger.warning(
                "[mineru_rag] read_image failed doc_id=%d sha=%s",
                document_id, sha, exc_info=True,
            )
            path = None
        if path is None:
            missing_count += 1
            return m.group(0)  # 保留原引用
        try:
            blob = path.read_bytes()
        except Exception:
            logger.warning(
                "[mineru_rag] read image bytes failed doc_id=%d sha=%s",
                document_id, sha, exc_info=True,
            )
            missing_count += 1
            return m.group(0)
        if len(blob) > _LARGE_IMAGE_WARN_BYTES:
            large_count += 1
        b64 = base64.b64encode(blob).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"

    result = _IMAGE_REL_PATH_PATTERN.sub(_sub, markdown)

    if matched_count:
        logger.info(
            "[mineru_rag] inlined images doc_id=%d total=%d missing=%d large=%d",
            document_id, matched_count, missing_count, large_count,
        )
        if missing_count:
            logger.warning(
                "[mineru_rag] some images missing on disk doc_id=%d count=%d",
                document_id, missing_count,
            )
        if matched_count > _MANY_IMAGES_WARN_COUNT:
            logger.warning(
                "[mineru_rag] many images in doc doc_id=%d count=%d "
                "(response may be large)", document_id, matched_count,
            )

    return result


# ==========================================
# 文档一致性 GC（MySQL mineru_documents 为真相源，清 FS / Milvus 孤儿）
# ==========================================
# 非终态任务集合：这些 did 的数据可能在途（MySQL 最后写是 ingest 常态，不是异常）
_GC_INFLIGHT_STATES = frozenset({"pending", "parsing", "ingesting"})


async def _collect_inflight_doc_ids() -> set[int]:
    """SCAN mineru:task:*，取非终态任务的 document_id 集合（GC 保护集之一）。

    单条 payload 损坏只 WARN 跳过（无 did 信息可保护，FS mtime 宽限期兜底）。
    Redis 整体异常由 caller catch（本轮 GC 跳过，绝不因保护集缺失而误删）。
    """
    from app.db.redis.clients import str_redis_client

    ids: set[int] = set()
    async for key in str_redis_client.scan_iter(match="mineru:task:*"):
        raw = await str_redis_client.get(key)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            logger.warning("[mineru doc gc] corrupted task payload, skip: %s", key)
            continue
        if not isinstance(payload, dict) or payload.get("state") not in _GC_INFLIGHT_STATES:
            continue
        did = payload.get("document_id")
        if isinstance(did, int) and did > 0:
            ids.add(did)
    return ids


async def _collect_meta_pending_pairs() -> tuple[set[tuple[int, int]], set[int]]:
    """LRANGE mineru:meta_pending 只读取 (eid, did) 对（GC 保护集之二）。

    严禁 lpop：pop_meta_pending_batch 是破坏性消费，归启动期 _mineru_meta_reconcile
    专用；GC 只读，否则会抢走对账队列的补偿 entry。
    """
    from app.db.redis.clients import str_redis_client

    pairs: set[tuple[int, int]] = set()
    dids: set[int] = set()
    entries = await str_redis_client.lrange("mineru:meta_pending", 0, -1)
    for raw in entries:
        try:
            entry = json.loads(raw)
            eid = int(entry["eid"])
            did = int(entry["did"])
        except (ValueError, TypeError, KeyError):
            logger.warning("[mineru doc gc] malformed meta_pending entry, skip: %r", raw)
            continue
        pairs.add((eid, did))
        dids.add(did)
    return pairs, dids


def _iter_milvus_pairs_sync(coll_name: str) -> list[tuple[int, int]]:
    """同步 MilvusClient.query_iterator 全量扫描集合的 (eid, did) 对。

    AsyncMilvusClient 无 query_iterator 且 query 的 offset+limit 有 16384 上限，
    全量扫描只能走同步迭代器（asyncio.to_thread 调用，GC 低频可占线程）。
    """
    from app.agent.rag.mineru_rag.milvus_client import get_milvus_client

    client = get_milvus_client()
    # GC 扫描前自愈：server 重启 / 版本切换后 load 易失，query_iterator 会报
    # collection not loaded（2026-09 Milvus 版本切换事故的直接报错点）
    ensure_loaded(client, coll_name)
    out: list[tuple[int, int]] = []
    it = client.query_iterator(
        collection_name=coll_name,
        batch_size=1000,
        filter="",
        output_fields=["document_id", "enterprise_id"],
    )
    try:
        while True:
            batch = it.next()
            if not batch:
                break
            for row in batch:
                try:
                    out.append((int(row["enterprise_id"]), int(row["document_id"])))
                except (KeyError, TypeError, ValueError):
                    continue
    finally:
        close = getattr(it, "close", None)
        if callable(close):
            close()
    return out


def _scan_fs_doc_dirs(
    mysql_dids: set[int],
    protected_dids: set[int],
) -> tuple[set[int], set[int]]:
    """扫描 raw_files 一级子目录，返回（孤儿 did 集合, 宽限期内跳过的 did 集合）。

    - FS 目录仅按 did 组织（无 eid 维度）：任一企业 MySQL 有该 did 行即保留
    - 目录 mtime 距今 < mineru_doc_gc_grace_hours（默认 24h）视为在途，跳过
      （覆盖任务状态机已死但数据刚写的边缘 + Redis 故障兜底）
    - 非数字目录名：WARN 跳过不炸（不删未知目录）
    """
    base = Path(settings.mineru_raw_files_dir)
    orphans: set[int] = set()
    fresh: set[int] = set()
    if not base.is_dir():
        return orphans, fresh

    now = datetime.now()  # 本地即北京墙上时间
    grace = timedelta(hours=settings.mineru_doc_gc_grace_hours)
    try:
        entries = list(base.iterdir())
    except OSError:
        logger.warning("[mineru doc gc] scan raw_files dir failed: %s", base, exc_info=True)
        return orphans, fresh

    for entry in entries:
        if not entry.is_dir():
            continue
        if not entry.name.isdigit():
            logger.warning("[mineru doc gc] non-numeric dir in raw_files, skip: %s", entry.name)
            continue
        did = int(entry.name)
        if did <= 0 or did in mysql_dids or did in protected_dids:
            continue
        try:
            mtime = datetime.fromtimestamp(entry.stat().st_mtime)
        except OSError:
            logger.warning("[mineru doc gc] stat dir failed, skip: %s", entry.name, exc_info=True)
            continue
        if now - mtime < grace:
            fresh.add(did)
            continue
        orphans.add(did)
    return orphans, fresh


async def agc_orphan_documents() -> dict:
    """一致性 GC：删 MySQL mineru_documents 之外的 FS / Milvus 孤儿。

    真相链（决定保护集设计）：ingest 顺序为 Redis dedup 检查 → MinerU 解析 →
    FS 落盘 → Milvus insert → MySQL upsert 最后写且 fire-and-forget（失败入
    Redis meta_pending 等启动对账）。因此「MySQL 没有」是常态窗口而非必然孤儿，
    三重保护集命中任一即跳过：①非终态任务的 did ②meta_pending 的 (eid, did)
    ③FS 目录 mtime 宽限期内。

    判定粒度：MySQL 唯一键 (enterprise_id, document_id)，同名文档跨企业同 did；
    Milvus 孤儿按 (eid, did) 对级（adelete 叠加 eid filter 防跨租户误删）；
    FS 目录仅按 did，用 MySQL did 并集保护。

    删除动作全部幂等（Milvus delete 不存在行不报错 / rmtree 幂等 / Redis del
    幂等），多 pod 并发重跑无害，不加分布式锁（与现有 GC loop 一致）。

    永不抛业务异常（分阶段 + 单项 try/except），返回统计 dict。
    """
    stats: dict = {
        "milvus_deleted_pairs": 0,
        "fs_deleted_dirs": 0,
        "dedup_deleted": 0,
        "protected_dids": 0,
    }

    # ---- 阶段 1：保护集（任一来源失败即放弃本轮——保护集缺失比不 GC 危险）----
    try:
        inflight_dids = await _collect_inflight_doc_ids()
    except Exception:
        logger.warning("[mineru doc gc] collect inflight tasks failed, abort this round", exc_info=True)
        return stats
    try:
        mp_pairs, mp_dids = await _collect_meta_pending_pairs()
    except Exception:
        logger.warning("[mineru doc gc] read meta_pending failed, abort this round", exc_info=True)
        return stats
    protected_dids = inflight_dids | mp_dids
    stats["protected_dids"] = len(protected_dids)

    # ---- 阶段 2：MySQL 真相集 ----
    try:
        mysql_pairs = set(await repo_mysql.alist_all_document_pairs())
        mysql_dids = {did for _, did in mysql_pairs}
    except Exception:
        logger.warning("[mineru doc gc] load mysql truth set failed, abort this round", exc_info=True)
        return stats

    # ---- 阶段 3：Milvus 双集合扫描（(eid, did) 对级）----
    milvus_pairs: set[tuple[int, int]] = set()
    try:
        aclient = await get_async_milvus_client()
        for coll in (settings.mineru_rag_chapter_coll, settings.mineru_rag_sentence_coll):
            try:
                if not await repo.ahas_collection(aclient, coll):
                    continue
                milvus_pairs.update(await asyncio.to_thread(_iter_milvus_pairs_sync, coll))
            except Exception:
                logger.warning("[mineru doc gc] scan collection failed, abort this round: %s", coll, exc_info=True)
                return stats  # 扫描不完整时放弃本轮（漏扫的企业对会被误删）
    except Exception:
        logger.warning("[mineru doc gc] connect milvus failed, abort this round", exc_info=True)
        return stats

    # 孤儿对 = Milvus 对 − MySQL 对 − meta_pending 对 − 在途任务 did（did 级，任务 payload 无 eid）
    milvus_orphans = {
        (eid, did)
        for (eid, did) in milvus_pairs
        if (eid, did) not in mysql_pairs
        and (eid, did) not in mp_pairs
        and did not in inflight_dids
    }

    # ---- 阶段 4：FS 扫描 + mtime 宽限（did 级，MySQL did 并集保护）----
    fs_orphans, fs_fresh = _scan_fs_doc_dirs(mysql_dids, protected_dids)

    # ---- 阶段 5：逐项删除（单项失败不阻塞其余）----
    for eid, did in sorted(milvus_orphans):
        try:
            await repo.adelete_by_document(aclient, did, filter_expr=f"enterprise_id == {eid}")
            stats["milvus_deleted_pairs"] += 1
            # dedup 双形态清理统一入口：enterprise_id 已知时 per-eid + legacy 一次删
            meta = raw_files.read_meta(did)
            sha = (meta or {}).get("content_sha256")
            await _adelete_dedup_key(did, sha, enterprise_id=eid)
            stats["dedup_deleted"] += 1
            logger.info("[mineru doc gc] deleted milvus orphan eid=%d did=%d", eid, did)
        except Exception:
            logger.warning(
                "[mineru doc gc] delete milvus orphan failed eid=%d did=%d", eid, did, exc_info=True,
            )

    for did in sorted(fs_orphans):
        try:
            raw_files.cleanup_document(did)
            stats["fs_deleted_dirs"] += 1
            # eid 未知（FS 目录无 eid 维度）：sha=None 走 scan fallback，值匹配 did 的全形态 key 删除
            await _adelete_dedup_key(did, None)
            stats["dedup_deleted"] += 1
            logger.info("[mineru doc gc] deleted fs orphan dir did=%d", did)
        except Exception:
            logger.warning("[mineru doc gc] delete fs orphan failed did=%d", did, exc_info=True)

    if milvus_orphans or fs_orphans or fs_fresh:
        logger.info(
            "[mineru doc gc] round done: milvus_deleted=%d fs_deleted=%d dedup_deleted=%d "
            "protected_dids=%d grace_skipped=%d",
            stats["milvus_deleted_pairs"], stats["fs_deleted_dirs"], stats["dedup_deleted"],
            stats["protected_dids"], len(fs_fresh),
        )
    return stats

