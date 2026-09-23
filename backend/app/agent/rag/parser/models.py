"""MinerU 相关 Pydantic 模型。

两类：
1. MinerU content_list 原生块模型（`ContentBlock`）：严格对应 MinerU 返回的 JSON，
   字段名保持 MinerU 原生（`table_caption` / `image_caption` 等），不在此处改名。
2. 适配后的内部模型（`TableInline` / `ImageInline` / `ChapterDraft` / `ParseResult`）：
   adapter 把 MinerU 原生字段映射到我们的命名（`table_title` / `image_title`）。

**三层标题字段不混淆**：
- `document_title`：整篇文档标题（API 请求参数）
- `chapter_title`：章节标题（MinerU text_level=1）
- `table_title`：表格自己的标题（来自 MinerU table_caption[0]，可能为 null）
- `image_title`：图片标题/图表题（来自 MinerU image_caption[0]，可能为 null）
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ConfigDict


# ==========================================
# MinerU content_list 原生块（adapter 输入）
# ==========================================
class ContentBlock(BaseModel):
    """MinerU content_list 单个元素。

    MinerU 不同 type 的块字段差异较大，这里用宽松 model_config（extra=allow）兼容，
    业务里只读自己关心的字段。

    常见 type：
    - text：正文（text_level=1 表示一级标题，作为章节切点）
    - table：表格（table_body=HTML，table_caption=list[str]，table_footnote）
    - image：图片（img_path=images/xxx.jpg，image_caption=list[str]）
    - equation：行间公式（text=LaTeX 带 $ 定界，img_path=渲染图）
    - code：代码块（code_body + code_caption/code_footnote）
    - list：列表（list_items=list[str]）
    - chart：图表（vlm 后端，img_path + content=原始 Markdown，沿用 image_caption）
    """
    model_config = ConfigDict(extra="allow")

    type: str
    text: str | None = None
    text_level: int | None = None
    page_idx: int | None = None

    # table 专属
    table_body: str | None = None
    table_caption: list[str] | None = None
    table_footnote: list[str] | None = None
    # image 专属（MinerU 输出的路径形如 images/abc123.jpg）
    img_path: str | None = None
    image_caption: list[str] | None = None
    image_footnote: list[str] | None = None
    # list 专属
    list_items: list[str] | None = None
    # code 专属
    code_body: str | None = None
    code_caption: list[str] | None = None
    code_footnote: list[str] | None = None
    # 通用扩展字段
    sub_type: str | None = None      # list 子类型(text/ref_text)；image/chart 视觉子类型(如 seal)
    text_format: str | None = None   # equation 的格式标记(latex)
    content: str | None = None       # chart 块的原始 Markdown 表格文本(vlm 后端)


# ==========================================
# 适配后内部模型（adapter 输出 → service 消费）
# ==========================================
class TableInline(BaseModel):
    """章节内的表格条目（嵌在 chapter.tables list 里）。

    - `seq`：章节内阅读流序号（text/table/image 共同编号，0-based，开新章节 reset）
    - `table_title`：表格**自己的**标题，来自 MinerU `table_caption[0]`；未识别为 null
    """
    seq: int
    table_title: str | None = None
    table_html: str
    table_markdown: str
    page_idx: int = 0


class ImageInline(BaseModel):
    """章节内的图片条目（嵌在 chapter.images list 里）。

    - `seq`：章节内阅读流序号（与 tables 共享同一序号空间）
    - `image_title`：图片**自己的**标题（图表题），来自 MinerU `image_caption[0]`；未识别为 null
    - `image_sha`：图片文件 stem（MinerU 图片文件名去掉扩展名）
    - `image_path`：落盘后由 service 层回填，相对项目根
    """
    seq: int
    image_title: str | None = None
    image_sha: str
    image_path: str | None = None
    page_idx: int = 0


class ChapterDraft(BaseModel):
    """单章节草稿（adapter 输出，service 层落盘 + 入库）。

    `paragraphs` 只在 adapter 与预览响应里有；**不会**进 Milvus chapter 集合
    （集合里只存 join 后的 chapter_text）。
    """
    chapter_id: int
    chapter_title: str
    paragraphs: list[str] = Field(default_factory=list)
    tables: list[TableInline] = Field(default_factory=list)
    images: list[ImageInline] = Field(default_factory=list)

    @property
    def char_count(self) -> int:
        return sum(len(p) for p in self.paragraphs)


class ParseResult(BaseModel):
    """adapter 顶层输出。

    `images_zip_bytes` key 是图片 sha（文件名 stem），value 是图片字节。
    service 层负责把它们落盘到 raw_files/{doc_id}/images/<sha>.jpg。

    天然去重：同 sha 只存一份（MinerU ZIP 内本就按文件名去重）。
    """
    document_title: str
    document_id: int
    chapters: list[ChapterDraft]
    images_zip_bytes: dict[str, bytes] = Field(default_factory=dict)
    raw_meta: dict[str, Any] = Field(default_factory=dict)
