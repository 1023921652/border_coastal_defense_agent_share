"""RAG 接口的 Pydantic 模型。

文档 → chapter → sentence chunk 三层结构：
- DocumentInput：API 接收的最小单元（等同于 raw_documents.json 里一项）
  title 形如「大文章标题 - 章节标题」，service 层负责拆分。
- IngestStats / DeleteStats：批量操作统计
- SearchResult / ChapterOut / SentenceHit：父子查询响应
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints


class DocumentInput(BaseModel):
    """单条 chapter 提交载荷；多次提交相同 document_title 会追加 chapter。"""
    title: str = Field(..., description='"大文章标题 - 章节标题"；无分隔符时整段视为 doc 与 chap 同名')
    chapter_id: int = Field(..., ge=0, description="文档内唯一；不同文档可重复")
    paragraphs: list[str] = Field(..., min_length=1, description="段落列表，会 join 成 chapter_text")


class IngestStats(BaseModel):
    inserted_chapters: int
    inserted_sentences: int


class SentenceHit(BaseModel):
    """sentence_collection 召回的 chunk 命中。"""
    chapter_id: int
    chunk_text: str
    score: float


class ChapterOut(BaseModel):
    chapter_id: int
    chapter_title: str
    chapter_text: str
    char_count: int


class SearchResult(BaseModel):
    """父子查询结果：聚合到 document 维度。"""
    document_id: int
    document_title: str
    document_score: float
    char_count: int
    retrieval_mode: str
    chapters: list[ChapterOut]
    sentence_hits: list[SentenceHit]


# ==========================================
# Contextual RAG 专用 DTO
# contextual_rag 子包的 sentence 集合比原版多一个 context 字段（LLM 生成的
# 上下文摘要），因此需要对应的命中/结果类型。其余 DTO（DocumentInput /
# IngestStats / SearchRequest / DocumentSummary / DeleteStats / CollectionInfo
# 等）全部复用上面的定义，不重复。
# ==========================================
class ContextualSentenceHit(BaseModel):
    """contextual_sentence_collection 召回的 chunk 命中。

    比 SentenceHit 多一个 context 字段：LLM 生成的文档级上下文摘要。
    """
    chapter_id: int
    chunk_text: str
    score: float
    context: str


class ContextualSearchResult(BaseModel):
    """Contextual RAG 父子查询结果：聚合到 document 维度。

    结构与 SearchResult 一致，仅 sentence_hits 类型换成 ContextualSentenceHit
    （带 context 字段）。
    """
    document_id: int
    document_title: str
    document_score: float
    char_count: int
    retrieval_mode: str
    chapters: list[ChapterOut]
    sentence_hits: list[ContextualSentenceHit]


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    top_k: int | None = Field(None, description="预留参数，当前由配置控制")
    category_ids: list[int] | None = Field(
        default=None,
        description="按分类多选 OR 检索（同 enterprise 内）；None=全部分类",
    )


class DocumentSummary(BaseModel):
    document_id: int
    document_title: str
    chapter_count: int
    total_chars: int
    category_id: int | None = Field(
        default=None,
        description="所属分类 ID（None=未分类；-1=Milvus 哨兵，对外应转为 None）",
    )
    category_name: str | None = Field(
        default=None,
        description="所属分类名称（list 接口 join 出来；搜索接口可空）",
    )
    folder_id: int | None = Field(default=None, description="所属文件夹 ID（None=知识库根）")
    folder_name: str | None = Field(default=None, description="所属文件夹名（list 接口 join）")
    visibility: Literal["public", "private"] = Field(
        default="private", description="可见性：public=同企业；private=仅 owner",
    )
    owner_user_id: int | None = Field(default=None, description="所有者 user_id")


class DeleteStats(BaseModel):
    document_id: int
    deleted_chapters: int
    deleted_sentences: int


class DeleteDocumentsRequest(BaseModel):
    """批量删除文档的请求载荷。"""
    document_ids: list[int] = Field(..., min_length=1)


class CollectionInfo(BaseModel):
    """单个集合的元信息。is_rag_collection 标记是否为 RAG 管理的两个集合。"""
    name: str
    row_count: int
    is_rag_collection: bool


class DeleteCollectionsRequest(BaseModel):
    """批量删除集合的请求载荷。允许任意集合名，前端自行二次确认。"""
    collection_names: list[str] = Field(..., min_length=1)


class DeleteCollectionsResult(BaseModel):
    """批量删除集合结果：部分成功不阻塞其余项。"""
    deleted: list[str]
    failed: list[dict]


# ==========================================
# MinerU RAG 专用 DTO
# - TableInline / ImageInline：嵌在 chapter.tables / chapter.images list 里
# - MineruChapterOut / MineruSearchResult：搜索响应
# - ParsedChapter / ParsePreviewResponse：/parse 预览响应
# - MineruIngestStats：/documents 入库统计
# - MineruTaskState / MineruTaskResponse：异步任务状态
# ==========================================
class TableInline(BaseModel):
    """章节内的表格条目。table_title 来自 MinerU table_caption[0]，可能为 None。

    注意：`app/rag/parser/models.py` 也有 TableInline（adapter 输出）。
    两个类字段完全一致但 Pydantic v2 严格区分实例类型，所以 service 层构造
    ParsedChapter 时需要用 schemas.TableInline。adapter 输出的 parser.TableInline
    通过 .model_dump() 转换为 dict 后再 model_validate 进 schemas.TableInline。
    """
    seq: int = Field(description="章节内阅读流序号（0-based，含 text 块共同编号）")
    table_title: str | None = Field(
        default=None,
        description="表格自己的标题，如「表一 历年经济走势」；未识别为 null",
    )
    table_html: str
    table_markdown: str
    page_idx: int = 0


class ImageInline(BaseModel):
    """章节内的图片条目。image_title 来自 MinerU image_caption[0]，可能为 None。"""
    seq: int
    image_title: str | None = Field(
        default=None,
        description="图片自己的标题（图表题），如「图一 组织架构图」；未识别为 null",
    )
    image_sha: str
    image_path: str | None = None
    page_idx: int = 0


class MineruChapterOut(ChapterOut):
    """chapter + tables / images（各自按 seq 升序）。"""
    chapter_score: float = Field(
        default=0.0,
        description="章节级相关性分数（fulltext=BM25 / dense=该章最高 sentence 分数）；"
        "top-N 模式下 chapters 按此降序，chapters[0] 为最相关章节",
    )
    tables: list[TableInline] = Field(default_factory=list)
    images: list[ImageInline] = Field(default_factory=list)


class MineruSearchResult(BaseModel):
    """MinerU RAG 父子 / BM25 查询结果。"""
    document_id: int
    document_title: str
    document_score: float
    char_count: int
    retrieval_mode: str
    chapters: list[MineruChapterOut]
    sentence_hits: list[SentenceHit] = Field(default_factory=list)


class MineruIngestStats(IngestStats):
    """/documents 入库统计（扩展 IngestStats）。"""
    inserted_tables: int = 0
    inserted_images: int = 0
    original_filename: str | None = None
    content_sha256: str | None = None
    already_ingested: bool = False  # 幂等命中时为 True
    document_id: int | None = Field(
        default=None,
        description="CRC32(title)；幂等命中时返已存在的 doc_id",
    )
    category_id: int | None = Field(
        default=None,
        description="入库时绑定的分类 ID；None=未分类。dedup 命中时返 existing_category_id 同值",
    )
    existing_category_id: int | None = Field(
        default=None,
        description="dedup 命中时返已存在文档的 category_id；None=未分类或未命中。"
        "前端用于提示「该文档已在 [X 库]，未重复入库」",
    )


class ParsedChapter(BaseModel):
    """/parse 预览用的单章视图（paragraphs 仅在此处出现，不入库）。

    v10：新增 `chapter_text` 字段（= `"\n".join(paragraphs)`），便于前端直接展示
    与人工核对；`paragraphs` 仍保留以支持段落级渲染。
    """
    chapter_id: int
    chapter_title: str
    chapter_text: str = Field(default="", description='= "\\n".join(paragraphs)')
    paragraphs: list[str] = Field(default_factory=list)
    tables: list[TableInline] = Field(default_factory=list)
    images: list[ImageInline] = Field(default_factory=list)


class ParsePreviewResponse(BaseModel):
    document_title: str
    document_id: int
    chapters: list[ParsedChapter]
    table_count: int
    image_count: int


class MineruTaskResponse(BaseModel):
    """异步任务当前状态快照。"""
    task_id: str
    state: str  # pending | parsing | ingesting | ready | failed
    document_id: int | None = None
    progress: int = 0
    error: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    already_ingested: bool = Field(
        default=False,
        description="dedup 命中时为 True：该 sha256 文档已存在，未重复入库",
    )
    existing_category_id: int | None = Field(
        default=None,
        description="dedup 命中时返已存在文档的 category_id；前端用于「该文档已在 [X 库」提示",
    )


# ==========================================
# MinerU RAG 分类管理 DTO（v2 新增）
# - MineruCategoryCreate / Update：HTTP body
# - MineruCategoryOut：HTTP response（含 document_count）
# - DocumentCategoryUpdate / BatchCategoryUpdate / BatchCategoryResult：文档分类调整
# ==========================================
import re as _re

_CATEGORY_CODE_PATTERN = r"^[a-z][a-z0-9_]{1,31}$"

# 分类显示名：strip 归一化（防「 法规类 」绕过同企业 name 唯一约束）。
# 项目 pydantic < 2.11 的 StringConstraints 无 strip 参数，用 BeforeValidator 前置剥离；
# metadata 顺序即校验顺序：strip 先于 min_length（全空格输入 strip 后空串 → 422）
def _strip_category_name(v: object) -> object:
    return v.strip() if isinstance(v, str) else v


CategoryName = Annotated[
    str,
    BeforeValidator(_strip_category_name),
    StringConstraints(min_length=1, max_length=64),
]


class MineruCategoryCreate(BaseModel):
    """POST /categories body。

    code 规则：[a-z][a-z0-9_]{1,31}，即字母开头 + 字母数字下划线，2-32 字符。
    code 创建后不可改（PATCH 不接受此字段）。
    code 缺省时后端自动生成 `cat_<8位hex>`（service.acreate_category_workspace）。
    visibility：
    - public：同企业全员可见（如 seed-defaults 创建的 regulation/plan/technical）
    - private：仅 owner_user_id 可见（默认）
    """
    code: str | None = Field(
        default=None,
        pattern=_CATEGORY_CODE_PATTERN,
        description="可选；缺省时后端自动生成 cat_<8位hex>",
    )
    name: CategoryName = Field(..., description="显示名（strip 归一化；同企业内唯一，重名 409）")
    description: str | None = Field(default=None, max_length=256)
    sort_order: int = Field(default=0, ge=0, le=10000)
    visibility: Literal["public", "private"] = Field(
        default="private", description="public=同企业可见；private=仅 owner 可见（默认）"
    )


class MineruCategoryUpdate(BaseModel):
    """PATCH /categories/{id} body。code 不可改，故不在此 schema 中。"""
    name: CategoryName | None = Field(default=None, description="改名（同企业内唯一，重名 409）")
    description: str | None = Field(default=None, max_length=256)
    sort_order: int | None = Field(default=None, ge=0, le=10000)
    visibility: Literal["public", "private"] | None = Field(
        default=None, description="切换可见性（可选）"
    )


class MineruCategoryOut(BaseModel):
    """分类详情响应。document_count 仅在 list / detail 接口填充。

    is_virtual=True 表「未分类」虚拟条目（category_id IS NULL 文档的 UI 入口），
    由 service.alist_categories_workspace 在 count > 0 时注入；DB 无对应真实分类行。
    id=0 + code='uncategorized' 是 sentinel，前端按 is_virtual 识别。
    """
    id: int
    code: str
    name: str
    description: str | None = None
    sort_order: int
    visibility: Literal["public", "private"] = Field(
        default="private", description="public=同企业可见；private=仅 owner 可见"
    )
    owner_user_id: int | None = Field(default=None, description="所有者 user_id")
    document_count: int = Field(
        default=0,
        description="该分类下文档数（list 接口 join 出；create 时不计算）",
    )
    created_at: str | None = None
    updated_at: str | None = None
    is_virtual: bool = Field(
        default=False,
        description="True=虚拟「未分类」条目（DB 无行），前端禁用编辑/删除",
    )


class DocumentCategoryUpdate(BaseModel):
    """PATCH /documents/{id}/category body。category_id=None 表示清空分类。"""
    category_id: int | None = Field(
        default=None,
        description="目标分类 ID；None=清空（SET NULL）",
    )


class BatchCategoryUpdate(BaseModel):
    """POST /documents/batch-category body。"""
    document_ids: list[int] = Field(..., min_length=1, max_length=500)
    category_id: int | None = Field(
        default=None,
        description="目标分类 ID；None=批量清空",
    )


class BatchCategoryResult(BaseModel):
    """POST /documents/batch-category 响应：部分成功不阻塞。"""
    updated: list[int] = Field(default_factory=list)
    failed: list[dict] = Field(default_factory=list)
    updated_count: int = 0
    failed_count: int = 0


# ==========================================
# MinerU RAG 工作空间扩展 DTO（文件夹 + 移动文档 + 导出/预览响应）
# ==========================================
class MineruFolderCreate(BaseModel):
    """POST /folders body。

    业务约束（service 层强制）：
    - parent_folder_id 非 NULL 时，其所属 folder.parent_folder_id 必须为 NULL（最多 1 层嵌套）
    - parent_folder_id 必须属于同一 category_id
    - visibility 不在此处指定：文件夹自动继承父 category 的 visibility（PATCH /categories/{id}
      改 visibility 时由 service cascade 同步所有子 folder）
    """
    category_id: int = Field(..., ge=1, description="所属知识库 ID")
    parent_folder_id: int | None = Field(
        default=None, ge=1, description="父文件夹 ID；NULL=知识库根目录下的文件夹"
    )
    name: str = Field(..., min_length=1, max_length=128, description="文件夹名")
    sort_order: int = Field(default=0, ge=0, le=10000)


class MineruFolderUpdate(BaseModel):
    """PATCH /folders/{id} body。

    category_id / parent_folder_id 不可改（移动用专门接口）。
    visibility 不可改：文件夹继承父 category 的 visibility，由 PATCH /categories/{id} cascade。
    """
    name: str | None = Field(default=None, min_length=1, max_length=128)
    sort_order: int | None = Field(default=None, ge=0, le=10000)


class MineruFolderOut(BaseModel):
    """文件夹详情响应。document_count 仅在 list 接口填充。

    visibility 始终等于父 category 的 visibility（继承）；保留此字段用于前端展示。
    """
    id: int
    category_id: int
    parent_folder_id: int | None = None
    name: str
    sort_order: int
    visibility: Literal["public", "private"] = "private"
    owner_user_id: int | None = None
    document_count: int = Field(default=0, description="该文件夹下文档数（不含子文件夹）")
    created_at: str | None = None
    updated_at: str | None = None


class DocumentFolderUpdate(BaseModel):
    """PATCH /documents/{id}/folder body：把文档移到指定文件夹（或清空回到知识库根）。

    业务约束：
    - folder_id 必须属于 target_category_id 指定的知识库
    - target_category_id 用于跨知识库移动时同时改 category；同库移动时与 folder.category_id 一致
    - folder_id=None + target_category_id=X：移到知识库 X 的根目录
    """
    folder_id: int | None = Field(default=None, description="目标文件夹 ID；None=知识库根目录")
    target_category_id: int = Field(
        ..., ge=1, description="目标知识库 ID（folder_id 非 None 时必须与此 folder 的 category 一致）"
    )


class MineruFolderMove(BaseModel):
    """PATCH /folders/{id}/category body：移动文件夹到目标分类根目录。

    仅支持根层（parent 恒置 NULL）；移到目标分类子文件夹下不在本期范围。
    """
    target_category_id: int = Field(..., ge=1, description="目标知识库 ID")


class BatchDocumentFolderUpdate(BaseModel):
    """POST /documents/batch-folder body：批量移动文档到文件夹。"""
    document_ids: list[int] = Field(..., min_length=1, max_length=500)
    folder_id: int | None = Field(default=None, description="目标文件夹 ID；None=知识库根目录")
    target_category_id: int = Field(..., ge=1, description="目标知识库 ID")


class DocumentMarkdownResponse(BaseModel):
    """GET /documents/{id}/markdown 响应：从 Milvus 拉所有 chapter 拼接成 markdown。"""
    document_id: int
    document_title: str
    markdown: str = Field(default="", description="拼接后的 markdown；空字符串=无 chapter")
    chapter_count: int = Field(default=0, description="参与的 chapter 数")


# ==========================================
# 原始文档预览（/parse/raw）
# ==========================================
# 与 ParsePreviewResponse 区别：
# - ParsePreviewResponse：RAG 切分预览（chapter 化、丢原始 md、图片仅给 sha）
# - DocumentRawPreviewResponse：MinerU 原始 .md 文件 + 图片 base64 inline，适合「文档浏览」
class RawImageItem(BaseModel):
    """原始解析预览的单图条目（base64 inline，前端可直接 <img> / markdown 渲染）。"""
    sha: str
    data_url: str = Field(..., description="data:image/{mime};base64,...")
    mime: str
    size_bytes: int


class DocumentRawPreviewResponse(BaseModel):
    """POST /v1/mineru_rag/parse/raw 响应。

    - `markdown`：MinerU 输出的原始 .md 文件内容（含表格 HTML 标签）
    - `images`：所有图片的 base64 data URL 列表；markdown 内引用形如
      `![](images/{sha}.jpg)`，前端用 sha 索引替换为 data_url
    """
    document_title: str
    markdown: str
    images: list[RawImageItem]
    image_count: int
    size_bytes: int = Field(default=0, description="markdown 字符数，前端展示用")
