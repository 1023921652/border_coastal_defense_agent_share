"""Mineru RAG MySQL async DAO（v2 新增：category + document 元信息）。

风格参照 chat/history/repository.py：接收 eid / uid 显式参数（非 ctx），
SQL 异常抛原样由 caller 决策；所有 WHERE 必带 enterprise_id（租户隔离）。

约束：
- 跨租户访问返 None / 空列表 / rowcount=0（与 defense / chat_history 一致，防存在性泄露）
- code 不可改（aupdate_category 不接受 code 字段）
- document upsert：同 (eid, did) 复用 row（与 Milvus 追加 chapter 模式对齐）
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.agent.rag.mineru_rag.models import (
    MineruCategory,
    MineruDocument,
    MineruFolder,
    VISIBILITY_PUBLIC,
    VISIBILITY_PRIVATE,
)
from app.core.time import now_bj_naive
from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)


# ==========================================
# Category CRUD
# ==========================================
async def acreate_category(
    *,
    enterprise_id: int,
    code: str,
    name: str,
    description: Optional[str] = None,
    sort_order: int = 0,
    created_by_user_id: Optional[int] = None,
    visibility: str = VISIBILITY_PRIVATE,
    owner_user_id: Optional[int] = None,
    explicit_owner_none: bool = False,
) -> MineruCategory:
    """INSERT 一行分类；同 (eid, code) 已存在抛 IntegrityError（caller 翻 409）。

    visibility 默认 private；owner_user_id：
    - explicit_owner_none=False（默认）：None 时 fallback 取 created_by_user_id
      （private 时强烈推荐设置 owner，避免 owner_user_id 为 NULL 的私有库无人可见）
    - explicit_owner_none=True：尊重 None，写入 NULL（seed-defaults 用：公共库 owner=NULL）
    """
    resolved_owner = owner_user_id
    if resolved_owner is None and not explicit_owner_none:
        resolved_owner = created_by_user_id
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                insert(MineruCategory).values(
                    enterprise_id=enterprise_id,
                    code=code,
                    name=name,
                    description=description,
                    sort_order=sort_order,
                    created_by_user_id=created_by_user_id,
                    visibility=visibility,
                    owner_user_id=resolved_owner,
                    created_at=now_bj_naive(),
                    updated_at=now_bj_naive(),
                )
            )
            category_id = result.inserted_primary_key[0]
            cat = await s.get(MineruCategory, category_id)
            assert cat is not None
            return cat


async def aget_category(
    *,
    enterprise_id: int,
    category_id: int,
) -> Optional[MineruCategory]:
    """按 id 取分类；跨租户返 None。"""
    async with async_session_factory() as s:
        stmt = select(MineruCategory).where(
            and_(
                MineruCategory.enterprise_id == enterprise_id,
                MineruCategory.id == category_id,
            )
        )
        result = await s.execute(stmt)
        return result.scalar_one_or_none()


async def aget_category_by_code(
    *,
    enterprise_id: int,
    code: str,
) -> Optional[MineruCategory]:
    """按 (eid, code) 取分类；seed-defaults 幂等用。"""
    async with async_session_factory() as s:
        stmt = select(MineruCategory).where(
            and_(
                MineruCategory.enterprise_id == enterprise_id,
                MineruCategory.code == code,
            )
        )
        result = await s.execute(stmt)
        return result.scalar_one_or_none()


async def alist_categories(
    *,
    enterprise_id: int,
    user_id: Optional[int] = None,
    include_invisible: bool = False,
) -> list[MineruCategory]:
    """列出企业所有分类；可选 visibility 过滤。

    - include_invisible=True 或 user_id=None：返全部（admin / service 内部用）
    - 否则：只返 (visibility='public' OR owner_user_id=user_id) 的分类
    """
    async with async_session_factory() as s:
        stmt = select(MineruCategory).where(MineruCategory.enterprise_id == enterprise_id)
        if not include_invisible and user_id is not None:
            stmt = stmt.where(
                or_(
                    MineruCategory.visibility == VISIBILITY_PUBLIC,
                    MineruCategory.owner_user_id == user_id,
                )
            )
        stmt = stmt.order_by(
            MineruCategory.sort_order.asc(), MineruCategory.id.asc()
        )
        result = await s.execute(stmt)
        return list(result.scalars().all())


async def aupdate_category(
    *,
    enterprise_id: int,
    category_id: int,
    **fields: Any,
) -> int:
    """UPDATE 分类；返 rowcount（0=未命中/跨租户）。

    支持字段：name / description / sort_order / visibility（code / enterprise_id / owner_user_id 不可改）。
    """
    allowed = {"name", "description", "sort_order", "visibility"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return 0
    updates["updated_at"] = now_bj_naive()

    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                update(MineruCategory)
                .where(
                    and_(
                        MineruCategory.enterprise_id == enterprise_id,
                        MineruCategory.id == category_id,
                    )
                )
                .values(**updates)
            )
            return result.rowcount or 0


async def adelete_category(
    *,
    enterprise_id: int,
    category_id: int,
) -> int:
    """DELETE 分类；返 rowcount（0=未命中/跨租户）。

    ON DELETE SET NULL 自动把旗下文档 category_id 置空（FK 约束）。
    """
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                delete(MineruCategory).where(
                    and_(
                        MineruCategory.enterprise_id == enterprise_id,
                        MineruCategory.id == category_id,
                    )
                )
            )
            return result.rowcount or 0


async def avalidate_category_ids(
    *,
    enterprise_id: int,
    category_ids: list[int],
) -> list[int]:
    """校验 category_ids 是否属于当前 enterprise；返回合法子集（保序去重）。

    用于 search filter：caller 传 [1,2,99]，本函数过滤掉不属于当前 eid 的 99。
    防伪造 category_id 越权（虽 INVERTED 索引 filter 本身不会泄露，但语义要正确）。
    """
    if not category_ids:
        return []
    unique_ids = list(dict.fromkeys(i for i in category_ids if i > 0))
    if not unique_ids:
        return []
    async with async_session_factory() as s:
        stmt = select(MineruCategory.id).where(
            and_(
                MineruCategory.enterprise_id == enterprise_id,
                MineruCategory.id.in_(unique_ids),
            )
        )
        result = await s.execute(stmt)
        valid_set = {row[0] for row in result.all()}
    return [i for i in unique_ids if i in valid_set]


async def acount_documents_group_by_category(
    *,
    enterprise_id: int,
) -> dict[int, int]:
    """按 category_id 分组统计文档数；返 {category_id: count}。

    category_id 为 NULL 的文档不计入（前端列表只展示已分类的 count）。
    """
    async with async_session_factory() as s:
        stmt = (
            select(
                MineruDocument.category_id,
                func.count(MineruDocument.id),
            )
            .where(
                and_(
                    MineruDocument.enterprise_id == enterprise_id,
                    MineruDocument.category_id.isnot(None),
                )
            )
            .group_by(MineruDocument.category_id)
        )
        result = await s.execute(stmt)
        return {row[0]: int(row[1]) for row in result.all()}


async def acount_uncategorized_documents(
    *,
    enterprise_id: int,
) -> int:
    """统计 category_id IS NULL 的文档数（用于虚拟「未分类」条目注入判定）。

    跨租户隔离：WHERE enterprise_id 强制过滤。
    """
    async with async_session_factory() as s:
        stmt = select(func.count(MineruDocument.id)).where(
            and_(
                MineruDocument.enterprise_id == enterprise_id,
                MineruDocument.category_id.is_(None),
            )
        )
        result = await s.execute(stmt)
        return int(result.scalar() or 0)


# ==========================================
# Document 元信息（与 Milvus 双写）
# ==========================================
async def aupsert_document(
    *,
    enterprise_id: int,
    document_id: int,
    document_title: str,
    category_id: Optional[int] = None,
    original_filename: Optional[str] = None,
    size_bytes: Optional[int] = None,
    content_sha256: Optional[str] = None,
    mime_type: Optional[str] = None,
    chapter_count: int = 0,
    created_by_user_id: Optional[int] = None,
    folder_id: Optional[int] = None,
    visibility: str = VISIBILITY_PRIVATE,
    owner_user_id: Optional[int] = None,
) -> int:
    """INSERT ... ON DUPLICATE KEY UPDATE；返主键 id。

    同 (enterprise_id, document_id) 复用 row（与 Milvus 追加 chapter 模式一致）。
    update 时仅更新传入的非 None 字段 + updated_at；category_id 显式 None 表示不改。
    folder_id / visibility / owner_user_id 仅 INSERT 时填入；UPDATE 路径不动
      （由专门移动接口 / 修改接口负责，避免 fire-and-forget 误覆盖）。
    """
    insert_payload: dict[str, Any] = {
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
        "owner_user_id": owner_user_id if owner_user_id is not None else created_by_user_id,
        "created_at": now_bj_naive(),
        "updated_at": now_bj_naive(),
    }

    # ON DUPLICATE KEY UPDATE 字段：仅更新可能变化的字段（不动 enterprise_id / document_id）
    update_payload: dict[str, Any] = {"updated_at": now_bj_naive()}
    if original_filename is not None:
        update_payload["original_filename"] = original_filename
    if size_bytes is not None:
        update_payload["size_bytes"] = size_bytes
    if content_sha256 is not None:
        update_payload["content_sha256"] = content_sha256
    if mime_type is not None:
        update_payload["mime_type"] = mime_type
    if chapter_count > 0:
        update_payload["chapter_count"] = chapter_count
    # category_id 显式非 None 时才更新（None = 不改）
    if category_id is not None:
        update_payload["category_id"] = category_id

    from sqlalchemy.dialects.mysql import insert as mysql_insert

    stmt = mysql_insert(MineruDocument).values(**insert_payload)
    stmt = stmt.on_duplicate_key_update(**update_payload)

    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(stmt)
            # pymysql 返回 lastrowid（INSERT 路径）或 0（UPDATE 路径）
            # 用 query 反查保证拿到真实 id
            inserted_id = result.lastrowid
            if inserted_id:
                return int(inserted_id)
            # UPDATE 路径：反查
            sel = select(MineruDocument.id).where(
                and_(
                    MineruDocument.enterprise_id == enterprise_id,
                    MineruDocument.document_id == document_id,
                )
            )
            sel_result = await s.execute(sel)
            row = sel_result.one_or_none()
            return int(row[0]) if row else 0


async def aget_document(
    *,
    enterprise_id: int,
    document_id: int,
) -> Optional[MineruDocument]:
    """按 (eid, did) 取文档；跨租户返 None。"""
    async with async_session_factory() as s:
        stmt = select(MineruDocument).where(
            and_(
                MineruDocument.enterprise_id == enterprise_id,
                MineruDocument.document_id == document_id,
            )
        )
        result = await s.execute(stmt)
        return result.scalar_one_or_none()


async def alist_documents(
    *,
    enterprise_id: int,
    category_id: Optional[int] = None,
    folder_id: Optional[int] = None,
    user_id: Optional[int] = None,
    include_invisible: bool = False,
    limit: Optional[int] = None,
    offset: Optional[int] = None,
    root_only: bool = False,
    uncategorized: bool = False,
) -> list[MineruDocument]:
    """列出文档；可选 category_id / folder_id 过滤；按 updated_at DESC。

    跨租户：WHERE enterprise_id 强制隔离。
    visibility 过滤：include_invisible=False 且 user_id 非 None 时只返 public + owner 文档。

    folder_id 三态语义（解决「根目录双显」bug）：
    - folder_id=int + root_only=False → WHERE folder_id == int（查指定文件夹）
    - folder_id=None  + root_only=True  → WHERE folder_id IS NULL（查根目录）
    - folder_id=None  + root_only=False → 不加 folder_id 过滤（全部，导出场景用）

    service.alist_documents_workspace 在 folder_id=None 时强制 root_only=True，
    防止「知识库根目录列表混入子文件夹文档」。

    uncategorized=True：显式查 category_id IS NULL 的文档（虚拟「未分类」条目入口），
    与 category_id 参数互斥（uncategorized=True 时 category_id 必须为 None）。
    """
    async with async_session_factory() as s:
        stmt = select(MineruDocument).where(
            MineruDocument.enterprise_id == enterprise_id
        )
        if uncategorized:
            # 虚拟「未分类」条目：显式查 NULL
            stmt = stmt.where(MineruDocument.category_id.is_(None))
        elif category_id is not None:
            stmt = stmt.where(MineruDocument.category_id == category_id)
        if folder_id is not None:
            stmt = stmt.where(MineruDocument.folder_id == folder_id)
        elif root_only:
            # 显式查根目录：排除已归到子文件夹的文档
            stmt = stmt.where(MineruDocument.folder_id.is_(None))
        if not include_invisible and user_id is not None:
            stmt = stmt.where(
                or_(
                    MineruDocument.visibility == VISIBILITY_PUBLIC,
                    MineruDocument.owner_user_id == user_id,
                )
            )
        stmt = stmt.order_by(MineruDocument.updated_at.desc())
        if limit is not None and limit > 0:
            stmt = stmt.limit(limit)
            if offset is not None and offset > 0:
                stmt = stmt.offset(offset)
        result = await s.execute(stmt)
        return list(result.scalars().all())


async def aupdate_document_category(
    *,
    enterprise_id: int,
    document_id: int,
    category_id: Optional[int],
) -> int:
    """UPDATE 单文档 category_id；返 rowcount（0=未命中/跨租户）。

    category_id=None 表示把分类清空（SET NULL 语义）。
    """
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                update(MineruDocument)
                .where(
                    and_(
                        MineruDocument.enterprise_id == enterprise_id,
                        MineruDocument.document_id == document_id,
                    )
                )
                .values(category_id=category_id, updated_at=now_bj_naive())
            )
            return result.rowcount or 0


async def aupdate_documents_category_batch(
    *,
    enterprise_id: int,
    document_ids: list[int],
    category_id: Optional[int],
) -> int:
    """批量 UPDATE 多文档 category_id；返 rowcount。

    单事务内 IN(...)；不存在/跨租户的 id 自然 rowcount < len(ids)。
    """
    if not document_ids:
        return 0
    unique_ids = list(dict.fromkeys(int(i) for i in document_ids if i > 0))
    if not unique_ids:
        return 0
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                update(MineruDocument)
                .where(
                    and_(
                        MineruDocument.enterprise_id == enterprise_id,
                        MineruDocument.document_id.in_(unique_ids),
                    )
                )
                .values(category_id=category_id, updated_at=now_bj_naive())
            )
            return result.rowcount or 0


async def acount_documents(
    *,
    enterprise_id: int,
    category_id: Optional[int] = None,
) -> int:
    """统计文档总数（可选按分类）。"""
    async with async_session_factory() as s:
        stmt = select(func.count(MineruDocument.id)).where(
            MineruDocument.enterprise_id == enterprise_id
        )
        if category_id is not None:
            stmt = stmt.where(MineruDocument.category_id == category_id)
        result = await s.execute(stmt)
        return int(result.scalar() or 0)


async def aset_documents_category_null_by_category(
    *,
    enterprise_id: int,
    category_id: int,
) -> int:
    """把指定分类下所有文档 category_id 置 NULL。

    与 FK ondelete=SET NULL 互为兜底：MySQL FK 触发后用不到；
    用于 service 层主动重置（如 Milvus 镜像批量 upsert -1 时）。
    """
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                update(MineruDocument)
                .where(
                    and_(
                        MineruDocument.enterprise_id == enterprise_id,
                        MineruDocument.category_id == category_id,
                    )
                )
                .values(category_id=None, updated_at=now_bj_naive())
            )
            return result.rowcount or 0


__all__ = [
    # Category
    "acreate_category",
    "aget_category",
    "aget_category_by_code",
    "alist_categories",
    "aupdate_category",
    "adelete_category",
    "avalidate_category_ids",
    "acount_documents_group_by_category",
    # Document
    "aupsert_document",
    "aget_document",
    "alist_documents",
    "aupdate_document_category",
    "aupdate_documents_category_batch",
    "acount_documents",
    "aset_documents_category_null_by_category",
    "aupdate_document_folder",
    "aupdate_documents_folder_batch",
    "alist_documents_for_export",
    "alist_all_document_pairs",
    # Folder
    "acreate_folder",
    "aget_folder",
    "alist_folders",
    "aupdate_folder",
    "adelete_folder",
    "avalidate_folder_ids",
    "acount_documents_group_by_folder",
]


# ==========================================
# Folder CRUD（v3 新增：工作空间文件夹）
# ==========================================
async def acreate_folder(
    *,
    enterprise_id: int,
    category_id: int,
    name: str,
    parent_folder_id: Optional[int] = None,
    sort_order: int = 0,
    visibility: str = VISIBILITY_PRIVATE,
    owner_user_id: Optional[int] = None,
    created_by_user_id: Optional[int] = None,
    explicit_owner_none: bool = False,
) -> MineruFolder:
    """INSERT 一行文件夹；同 (eid, cat, parent, name) 已存在抛 IntegrityError（caller 翻 409）。

    业务层应在调此函数前校验：
    - category 属于当前 eid
    - parent_folder_id（非 NULL 时）属于同 category_id 且其 parent_folder_id 为 NULL（防 2 层嵌套）

    注意：MySQL UNIQUE(eid, cat, parent, name) 约束中 NULL parent_folder_id 视为不冲突，
    因此根级文件夹（parent=NULL）的同名冲突不会在 DB 层抛 IntegrityError；
    业务层（service.acreate_folder_workspace）需要主动检查。
    """
    resolved_owner = owner_user_id
    if resolved_owner is None and not explicit_owner_none:
        resolved_owner = created_by_user_id
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                insert(MineruFolder).values(
                    enterprise_id=enterprise_id,
                    category_id=category_id,
                    parent_folder_id=parent_folder_id,
                    name=name,
                    sort_order=sort_order,
                    visibility=visibility,
                    owner_user_id=resolved_owner,
                    created_by_user_id=created_by_user_id,
                    created_at=now_bj_naive(),
                    updated_at=now_bj_naive(),
                )
            )
            folder_id = result.inserted_primary_key[0]
            folder = await s.get(MineruFolder, folder_id)
            assert folder is not None
            return folder


async def aget_folder(
    *,
    enterprise_id: int,
    folder_id: int,
) -> Optional[MineruFolder]:
    """按 id 取文件夹；跨租户返 None。"""
    async with async_session_factory() as s:
        stmt = select(MineruFolder).where(
            and_(
                MineruFolder.enterprise_id == enterprise_id,
                MineruFolder.id == folder_id,
            )
        )
        result = await s.execute(stmt)
        return result.scalar_one_or_none()


async def alist_folders(
    *,
    enterprise_id: int,
    category_id: int,
    parent_folder_id: Optional[int] = None,
    user_id: Optional[int] = None,
    include_invisible: bool = False,
) -> list[MineruFolder]:
    """列出指定 category 下的文件夹；可选 parent_folder_id + visibility 过滤。

    - parent_folder_id=None + want_root_only=False：返全部（不过滤 parent）
    - parent_folder_id 显式传值：仅返该 parent 下的子文件夹
    - 1 层嵌套业务约束：service 层若拉根级列表应传 parent_folder_id=None
    """
    async with async_session_factory() as s:
        stmt = select(MineruFolder).where(
            and_(
                MineruFolder.enterprise_id == enterprise_id,
                MineruFolder.category_id == category_id,
            )
        )
        if parent_folder_id is not None:
            stmt = stmt.where(MineruFolder.parent_folder_id == parent_folder_id)
        if not include_invisible and user_id is not None:
            stmt = stmt.where(
                or_(
                    MineruFolder.visibility == VISIBILITY_PUBLIC,
                    MineruFolder.owner_user_id == user_id,
                )
            )
        stmt = stmt.order_by(MineruFolder.sort_order.asc(), MineruFolder.id.asc())
        result = await s.execute(stmt)
        return list(result.scalars().all())


async def aupdate_folder(
    *,
    enterprise_id: int,
    folder_id: int,
    **fields: Any,
) -> int:
    """UPDATE 文件夹；返 rowcount（0=未命中/跨租户）。

    支持字段：name / sort_order / visibility
    （category_id / parent_folder_id 不可改：移动用专门的"删+建"或 update_document_folder）。
    """
    allowed = {"name", "sort_order", "visibility"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return 0
    updates["updated_at"] = now_bj_naive()

    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                update(MineruFolder)
                .where(
                    and_(
                        MineruFolder.enterprise_id == enterprise_id,
                        MineruFolder.id == folder_id,
                    )
                )
                .values(**updates)
            )
            return result.rowcount or 0


async def adelete_folder(
    *,
    enterprise_id: int,
    folder_id: int,
) -> tuple[int, int]:
    """单事务删除文件夹；返 (自身 DELETE rowcount, 旗下文档数含子文件夹)。

    旗下文档（挂在自身或子文件夹下）folder_id + category_id 置 NULL
    （归「未分类」，由前端虚拟条目呈现）。子文件夹仍由 self-FK
    ON DELETE CASCADE 级联删；文档 SET NULL 保留为兜底（正常路径
    已被显式 UPDATE 先行清空）。任一步失败整体回滚，不留中间态。
    """
    async with async_session_factory() as s:
        async with s.begin():
            sub_ids = list((await s.execute(
                select(MineruFolder.id).where(and_(
                    MineruFolder.enterprise_id == enterprise_id,
                    MineruFolder.parent_folder_id == folder_id,
                ))
            )).scalars().all())
            all_folder_ids = [folder_id, *sub_ids]
            # 统计与删除同事务：消除旧实现「先 count 后 delete」的竞态
            affected = int((await s.execute(
                select(func.count(MineruDocument.id)).where(and_(
                    MineruDocument.enterprise_id == enterprise_id,
                    MineruDocument.folder_id.in_(all_folder_ids),
                ))
            )).scalar() or 0)
            # 旗下文档归「未分类」（folder_id + category_id 双清）
            await s.execute(
                update(MineruDocument).where(and_(
                    MineruDocument.enterprise_id == enterprise_id,
                    MineruDocument.folder_id.in_(all_folder_ids),
                )).values(
                    folder_id=None,
                    category_id=None,
                    updated_at=now_bj_naive(),
                )
            )
            # 删主文件夹行（子文件夹 CASCADE 级联删）
            rc = (await s.execute(
                delete(MineruFolder).where(and_(
                    MineruFolder.enterprise_id == enterprise_id,
                    MineruFolder.id == folder_id,
                ))
            )).rowcount or 0
            return rc, affected


async def avalidate_folder_ids(
    *,
    enterprise_id: int,
    folder_ids: list[int],
) -> list[int]:
    """校验 folder_ids 是否属于当前 enterprise；返合法子集（保序去重）。"""
    if not folder_ids:
        return []
    unique_ids = list(dict.fromkeys(i for i in folder_ids if i > 0))
    if not unique_ids:
        return []
    async with async_session_factory() as s:
        stmt = select(MineruFolder.id).where(
            and_(
                MineruFolder.enterprise_id == enterprise_id,
                MineruFolder.id.in_(unique_ids),
            )
        )
        result = await s.execute(stmt)
        valid_set = {row[0] for row in result.all()}
    return [i for i in unique_ids if i in valid_set]


async def acount_documents_group_by_folder(
    *,
    enterprise_id: int,
    category_id: Optional[int] = None,
) -> dict[int, int]:
    """按 folder_id 分组统计文档数；返 {folder_id: count}。

    folder_id 为 NULL 的文档（知识库根文档）不计入。
    可选 category_id 进一步过滤（统计某知识库下各 folder 文档数）。
    """
    async with async_session_factory() as s:
        stmt = (
            select(
                MineruDocument.folder_id,
                func.count(MineruDocument.id),
            )
            .where(
                and_(
                    MineruDocument.enterprise_id == enterprise_id,
                    MineruDocument.folder_id.isnot(None),
                )
            )
            .group_by(MineruDocument.folder_id)
        )
        if category_id is not None:
            stmt = stmt.where(MineruDocument.category_id == category_id)
        result = await s.execute(stmt)
        return {row[0]: int(row[1]) for row in result.all()}


# ==========================================
# 文档移动接口（folder + category 同时改）
# ==========================================
async def aupdate_document_folder(
    *,
    enterprise_id: int,
    document_id: int,
    folder_id: Optional[int],
    category_id: int,
) -> int:
    """UPDATE 单文档 folder_id + category_id；返 rowcount（0=未命中/跨租户）。

    folder_id=None 表示移到知识库根目录；caller 必须保证 folder_id（非 None 时）
    属于 category_id 指定的知识库（service 层校验）。
    """
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                update(MineruDocument)
                .where(
                    and_(
                        MineruDocument.enterprise_id == enterprise_id,
                        MineruDocument.document_id == document_id,
                    )
                )
                .values(
                    folder_id=folder_id,
                    category_id=category_id,
                    updated_at=now_bj_naive(),
                )
            )
            return result.rowcount or 0


async def aupdate_documents_folder_batch(
    *,
    enterprise_id: int,
    document_ids: list[int],
    folder_id: Optional[int],
    category_id: int,
) -> int:
    """批量 UPDATE 多文档 folder_id + category_id；返 rowcount。"""
    if not document_ids:
        return 0
    unique_ids = list(dict.fromkeys(int(i) for i in document_ids if i > 0))
    if not unique_ids:
        return 0
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(
                update(MineruDocument)
                .where(
                    and_(
                        MineruDocument.enterprise_id == enterprise_id,
                        MineruDocument.document_id.in_(unique_ids),
                    )
                )
                .values(
                    folder_id=folder_id,
                    category_id=category_id,
                    updated_at=now_bj_naive(),
                )
            )
            return result.rowcount or 0


async def amove_folder_to_category_root(
    *,
    enterprise_id: int,
    folder_id: int,
    target_category_id: int,
    target_visibility: str,
    target_owner_user_id: Optional[int],
) -> int:
    """单事务级联移动文件夹到目标分类根层；返自身 UPDATE rowcount（0=未命中）。

    三步原子（任一步失败整体回滚）：
    1) SELECT 子文件夹 id 列表（业务层只允许 1 层嵌套，孙级不存在）
    2) UPDATE 自身（category_id + parent_folder_id 置 NULL + 继承目标分类
       visibility/owner_user_id）+ 子文件夹（category_id + 继承，parent 不变）
    3) UPDATE 旗下文档（挂在自身或子文件夹下）仅 category_id，folder_id 不变

    visibility/owner 继承是业务约束（folder.visibility 始终等于父
    category.visibility，与 acascade_folder_visibility_on_category_update 同源）。
    """
    async with async_session_factory() as s:
        async with s.begin():
            sub_ids = list((await s.execute(
                select(MineruFolder.id).where(and_(
                    MineruFolder.enterprise_id == enterprise_id,
                    MineruFolder.parent_folder_id == folder_id,
                ))
            )).scalars().all())
            # 自身：移到根层（parent 置 NULL）+ 继承目标分类 visibility/owner
            self_rc = (await s.execute(
                update(MineruFolder).where(and_(
                    MineruFolder.enterprise_id == enterprise_id,
                    MineruFolder.id == folder_id,
                )).values(
                    category_id=target_category_id,
                    parent_folder_id=None,
                    visibility=target_visibility,
                    owner_user_id=target_owner_user_id,
                    updated_at=now_bj_naive(),
                )
            )).rowcount or 0
            # 子文件夹：跟随分类 + 继承 visibility/owner（parent 不变）
            if sub_ids:
                await s.execute(
                    update(MineruFolder).where(and_(
                        MineruFolder.enterprise_id == enterprise_id,
                        MineruFolder.id.in_(sub_ids),
                    )).values(
                        category_id=target_category_id,
                        visibility=target_visibility,
                        owner_user_id=target_owner_user_id,
                        updated_at=now_bj_naive(),
                    )
                )
            # 旗下文档：仅改 category_id（folder_id 保持指向原文件夹）
            await s.execute(
                update(MineruDocument).where(and_(
                    MineruDocument.enterprise_id == enterprise_id,
                    MineruDocument.folder_id.in_([folder_id, *sub_ids]),
                )).values(
                    category_id=target_category_id,
                    updated_at=now_bj_naive(),
                )
            )
            return self_rc


async def alist_all_document_pairs() -> list[tuple[int, int]]:
    """全表轻量取 (enterprise_id, document_id) 对（GC 真相集，无租户过滤）。

    仅供一致性 GC / 对账使用：MySQL mineru_documents 为真相源，
    caller 用返回集合判定 FS / Milvus 中的孤儿。仅 SELECT 两列，全表扫描成本低。
    """
    async with async_session_factory() as s:
        rows = await s.execute(
            select(MineruDocument.enterprise_id, MineruDocument.document_id)
        )
        return [(int(r[0]), int(r[1])) for r in rows.all()]


async def alist_documents_for_export(
    *,
    enterprise_id: int,
    category_id: Optional[int] = None,
    folder_id: Optional[int] = None,
    limit: int = 100,
) -> list[MineruDocument]:
    """导出辅助：拉文档元信息列表（不带 visibility 过滤，由 service 层先校验 category 权限）。

    单次上限 100（service 层硬限），超限 caller 提示用户分批导出。
    """
    async with async_session_factory() as s:
        stmt = select(MineruDocument).where(
            MineruDocument.enterprise_id == enterprise_id
        )
        if category_id is not None:
            stmt = stmt.where(MineruDocument.category_id == category_id)
        if folder_id is not None:
            stmt = stmt.where(MineruDocument.folder_id == folder_id)
        stmt = stmt.order_by(MineruDocument.id.asc()).limit(limit)
        result = await s.execute(stmt)
        return list(result.scalars().all())
