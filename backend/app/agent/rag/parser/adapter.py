"""把 MinerU content_list 适配为内部 chapters。

核心逻辑：
1. 解压 ZIP → 提取 content_list + images/{sha: bytes}
2. **v10**：按 `text_level ∈ {1, 2}`（H1 和 H2）切章节，扁平结构不保留父子层级；
   H3+（`text_level >= 3`）当普通段落
3. **v10.2**：切点 chapter 的 `chapter_id` = H1/H2 触发顺序的连号（1, 2, 3, ...）；
   前言 chapter_id 固定 0，**始终保留**（含第一切点之前的全部前言正文，可被检索召回）
4. 维护章节内 seq 计数器（text/table/image 共享同一序号空间，每开新章节 reset）
5. table_caption[0] → table_title，image_caption[0] → image_title（可能为 None）
6. markdownify(html) → table_markdown
7. 单章 tables JSON 超 16000 字符 → 截断 + WARNING（避免超 Milvus VARCHAR(16384)）
8. **v11**：补齐 MinerU 官方内容块类型——list（list_items 成组 join）、
   equation（LaTeX 入正文，text 缺失时按 image 兜底）、code（caption + 围栏代码块）、
   chart（img_path 提 sha 进 images + content 原始 Markdown 入正文）；
   未处理类型（含 header/footer 等页面辅助块）聚合计数进 raw_meta["ignored_types"]

document_id = CRC32(document_title)（与 document_rag 一致，便于复用检索逻辑）。
"""
from __future__ import annotations

import logging
import zlib

try:
    # lazy import：markdownify 是新依赖（pyproject.toml 已加）
    from markdownify import markdownify as _html_to_md
except ImportError:  # pragma: no cover
    _html_to_md = None  # type: ignore[assignment]

from app.agent.rag.parser._zip import (
    enumerate_images,
    extract_content_list,
    sha_from_image_path,
)
from app.agent.rag.parser.models import (
    ChapterDraft,
    ContentBlock,
    ImageInline,
    ParseResult,
    TableInline,
)

logger = logging.getLogger(__name__)

# 单章 tables JSON 字符上限（Milvus VARCHAR(16384) 留 384 字符余量给 JSON 外框）
_TABLES_JSON_LIMIT = 16000
# 单章 images JSON 字符上限（VARCHAR(8192) 留 192 字符余量）
_IMAGES_JSON_LIMIT = 8000

# v10：章节切点级别（H1 和 H2 都切成独立 chapter，扁平结构）
# 如需调整为只切 H1，改为 (1,)；如需包含 H3，改为 (1, 2, 3)
CHAPTER_HEADING_LEVELS: tuple[int, ...] = (1, 2)


def _make_document_id(document_title: str) -> int:
    """CRC32 → INT64；与 document_rag 一致，跨插入稳定。"""
    return zlib.crc32(document_title.encode("utf-8"))


def _html_to_markdown(html: str) -> str:
    """HTML 表格 → Markdown 表格；markdownify 未装时退化为空串 + WARNING。"""
    if not html:
        return ""
    if _html_to_md is None:
        logger.warning("markdownify not installed; table_markdown left empty")
        return ""
    try:
        return _html_to_md(html).strip()
    except Exception:
        logger.exception("markdownify failed; returning raw html as fallback")
        return html


def _clean_title(title: str) -> str:
    """剥 MinerU 标题原文残留的 markdown 加粗记号（**）。

    MinerU 常把标题输出为「**边防域应急响应**」，直接作为 chapter_title
    入库会让检索结果展示层带记号；短章合并链更会放大成
    「A - **B** - 1.1 [**C**](...)」。只剥记号不截断（VARCHAR(512) 内安全）。
    """
    return title.replace("**", "").strip()


def _new_chapter(chapter_id: int, chapter_title: str) -> ChapterDraft:
    return ChapterDraft(chapter_id=chapter_id, chapter_title=_clean_title(chapter_title))


def _is_empty_chapter(ch: ChapterDraft) -> bool:
    return not ch.paragraphs and not ch.tables and not ch.images


def _merge_two(front: ChapterDraft, back: ChapterDraft) -> ChapterDraft:
    """合并两个相邻 chapter：front 在前，标题格式「front - back」。

    paragraphs / tables / images 全部拼接；char_count 由 property 自动累加。
    chapter_id 暂占位 0，由外层 _merge_short_chapters 统一重排。
    """
    return ChapterDraft(
        chapter_id=0,
        chapter_title=f"{front.chapter_title} - {back.chapter_title}",
        paragraphs=front.paragraphs + back.paragraphs,
        tables=front.tables + back.tables,
        images=front.images + back.images,
    )


def _merge_short_chapters(
    chapters: list[ChapterDraft], min_chars: int
) -> list[ChapterDraft]:
    """合并 char_count < min_chars 的 chapter：向后合并为主，末尾向前合并，递归到底。

    规则：
    - 短章 + 有后继 → 合并到后继（标题「前 - 后」），替换原两章，重新扫描当前位置
    - 短章 + 是末尾 → 向前合并到前一个（标题「前 - 末尾」）
    - 合并后仍短则继续合并，直到达标或只剩单个无法再合并
    - min_chars <= 0 视为关闭合并，原样返回
    """
    if min_chars <= 0 or len(chapters) <= 1:
        return chapters

    # 多轮扫描替代真递归：每轮若发生合并就从头重新扫描，保证递归合并到达标或无法再合
    changed = True
    while changed:
        changed = False
        for i, curr in enumerate(chapters):
            if curr.char_count >= min_chars:
                continue
            if i + 1 < len(chapters):
                # 向后合并到下一个
                merged = _merge_two(curr, chapters[i + 1])
                chapters = chapters[:i] + [merged] + chapters[i + 2:]
                changed = True
                break  # 重新从头扫描，确保合并结果若仍短会被继续处理
            elif i > 0:
                # 末尾短章：向前合并到前一个
                merged = _merge_two(chapters[i - 1], curr)
                chapters = chapters[: i - 1] + [merged]
                changed = True
                break
            # else: 只剩单个且过短，无法再合并，保留
    return chapters


def _pick_title(*candidates: list[str] | None) -> str | None:
    """从多个候选 list[str]（caption / footnote）里取第一个非空的 [0]。

    MinerU 不同 backend / 版本对表格 / 图片标题的输出位置不一致：
    多数情况 caption[0] 是标题，但有些情况下标题落在 footnote[0]。
    按传入顺序取第一个非空列表的首项。
    """
    for c in candidates:
        if c:
            return c[0]
    return None


def adapt(zip_bytes: bytes, document_title: str, min_char_count: int = 0) -> ParseResult:
    """MinerU ZIP → ParseResult（document_id 已计算）。

    min_char_count > 0 时：合并 char_count < min_char_count 的短 chapter 到后继
    （末尾向前合并），合并后 chapter_title 格式「前 - 后」，最后统一重排 chapter_id。
    """
    content_list = extract_content_list(zip_bytes)
    images_in_zip = enumerate_images(zip_bytes)

    chapters: list[ChapterDraft] = []
    # chapters[0]是 增加的章节表示其中的chapter_title是文档名
    current = _new_chapter(0, document_title)
    heading_counter = 0  # H1/H2 切点连号计数器（1, 2, 3, ...）
    local_seq = 0
    ignored_types: dict[str, int] = {}  # 未处理块类型 → 出现次数（进 raw_meta）

    for idx, block in enumerate(content_list,start=1):
        btype = block.type
        if btype == "text" and block.text_level in CHAPTER_HEADING_LEVELS:
            # H1 或 H2 触发新章节；chapter_id = H1/H2 触发顺序的连号
            # 无条件 append：preface（chapter_id=0，文档名占位章）也入列，
            # 第一切点之前的前言正文不再丢失（v11 修复，对齐 CLAUDE.md「chapter 0 占位文档名」约定）
            chapters.append(current)

            heading_counter += 1
            new_title = block.text.strip() if block.text else ""
            current = _new_chapter(
                chapter_id=heading_counter,
                chapter_title=new_title or f"chapter-{heading_counter}",
            )
            # 将章节chapter_title添加到paragraphs中
            current.paragraphs.append(current.chapter_title)
            local_seq = 0
        elif btype == "text":
            # H3+（text_level >= 3）或无 level 的 text → 当前 chapter 的段落
            if block.text:
                current.paragraphs.append(block.text)
                local_seq += 1
        elif btype == "table":
            html = block.table_body or ""
            table_title = _pick_title(block.table_caption, block.table_footnote)
            current.tables.append(
                TableInline(
                    seq=local_seq,
                    table_title=table_title,
                    table_html=html,
                    table_markdown=_html_to_markdown(html),
                    page_idx=int(block.page_idx or 0),
                )
            )
            # 表格数据也添加到chapter.paragraphs中，后面增加到chapter_text
            current.paragraphs.append(_html_to_markdown(html))
            if table_title:
                current.paragraphs.append(table_title)
            local_seq += 1
        elif btype == "image":
            sha = sha_from_image_path(block.img_path)
            if not sha:
                logger.debug("skip image block without img_path: idx=%d", idx)
                continue
            image_title = _pick_title(block.image_caption, block.image_footnote)
            current.images.append(
                ImageInline(
                    seq=local_seq,
                    image_title=image_title,
                    image_sha=sha,
                    image_path=None,  # 由 service 落盘后回填
                    page_idx=int(block.page_idx or 0),
                )
            )
            local_seq += 1
        elif btype == "list":
            # 列表块：list_items 成组 join 为单条 paragraph（RAG 切分不拆散列表项）。
            # MinerU 输出通常自带编号（如「1. xxx」），原样保留不重编号
            items = [s for s in (block.list_items or []) if s and s.strip()]
            if not items:
                logger.debug("skip empty list block: idx=%d", idx)
                continue
            current.paragraphs.append("\n".join(items))
            local_seq += 1
        elif btype == "equation":
            # 行间公式：LaTeX 在 text 字段（带 $ 定界），embedding 对 LaTeX 有语义理解，
            # 正文走文本；text 缺失的异常块按 image 兜底（img_path 提 sha），防内容全丢
            latex = (block.text or "").strip()
            if latex:
                current.paragraphs.append(latex)
                local_seq += 1
                continue
            sha = sha_from_image_path(block.img_path)
            if not sha:
                logger.debug("skip equation block without text/img_path: idx=%d", idx)
                continue
            current.images.append(
                ImageInline(
                    seq=local_seq,
                    image_title=None,
                    image_sha=sha,
                    image_path=None,  # 由 service 落盘后回填
                    page_idx=int(block.page_idx or 0),
                )
            )
            local_seq += 1
        elif btype == "code":
            # 代码块：caption（缺省回落 footnote[0]）+ 围栏代码块保语义。
            # MinerU 不提供语言标注，用裸 ``` 围栏
            code_title = _pick_title(block.code_caption, block.code_footnote)
            body = (block.code_body or "").strip()
            if not code_title and not body:
                logger.debug("skip empty code block: idx=%d", idx)
                continue
            if code_title:
                current.paragraphs.append(code_title)
            if body:
                current.paragraphs.append(f"```\n{body}\n```")
            local_seq += 1
        elif btype == "chart":
            # 图表块（vlm 后端）：本质是带文本的图——img_path 提 sha 进 images，
            # content（原始 Markdown 表格文本）与 caption 入正文；整块计 1 个 seq
            sha = sha_from_image_path(block.img_path)
            chart_title = _pick_title(block.image_caption, block.image_footnote)
            md_content = (block.content or "").strip()
            if not sha and not chart_title and not md_content:
                logger.debug("skip empty chart block: idx=%d", idx)
                continue
            if sha:
                current.images.append(
                    ImageInline(
                        seq=local_seq,
                        image_title=chart_title,
                        image_sha=sha,
                        image_path=None,  # 由 service 落盘后回填
                        page_idx=int(block.page_idx or 0),
                    )
                )
            if chart_title:
                current.paragraphs.append(chart_title)
            if md_content:
                current.paragraphs.append(md_content)
            local_seq += 1
        else:
            # 未处理类型（含 header/footer/page_number 等页面辅助块）：
            # 聚合计数进 raw_meta["ignored_types"]，日志保持 debug（长文档逐页出现不刷屏）
            ignored_types[btype] = ignored_types.get(btype, 0) + 1
            logger.debug("ignore unknown block type: %r at idx=%d", btype, idx)
    # 将最后一章插进去；空章（如纯空 preface）也保留，由短章合并机制自然吸收
    chapters.append(current)
    if min_char_count > 0:
        # 启用短章合并：合并 + chapter_id 全部按顺序重排为 1, 2, 3, ...
        # min_char_count=0（默认）时跳过，保持原 chapter_id 语义（向后兼容）
        chapters = _merge_short_chapters(chapters, min_char_count)
        for new_id, ch in enumerate(chapters, start=1):
            ch.chapter_id = new_id
    if all(_is_empty_chapter(c) for c in chapters):
        logger.warning(
            "adapter produced 0 chapters for document_title=%r (content_list len=%d)",
            document_title, len(content_list),
        )

    return ParseResult(
        document_title=document_title,
        document_id=_make_document_id(document_title),
        chapters=chapters,
        images_zip_bytes=images_in_zip,
        raw_meta={
            "content_list_len": len(content_list),
            "image_blob_count": len(images_in_zip),
            # 未处理块类型聚合计数（preview 响应可见）：页面辅助块（header/footer 等）
            # 与未来 MinerU 新版本类型都会出现在这里，便于升级时发现遗漏
            "ignored_types": dict(ignored_types),
        },
    )


def truncate_tables_json(doc_id: int, chapter_id: int, json_str: str) -> str:
    """单章 tables JSON 超 _TABLES_JSON_LIMIT 时截断 + 日志。

    简单实现：按字符截断再尝试补 ']'，失败返回原串（让 Milvus 自己拒，由上层回滚）。
    """
    if len(json_str) <= _TABLES_JSON_LIMIT:
        return json_str
    logger.warning(
        "chapter tables json too large, truncating: doc_id=%d chapter_id=%d len=%d",
        doc_id, chapter_id, len(json_str),
    )
    truncated = json_str[:_TABLES_JSON_LIMIT].rstrip(", ")
    return truncated if truncated.endswith("]") else truncated + "]"


def truncate_images_json(doc_id: int, chapter_id: int, json_str: str) -> str:
    """单章 images JSON 超 _IMAGES_JSON_LIMIT 时截断 + 日志。"""
    if len(json_str) <= _IMAGES_JSON_LIMIT:
        return json_str
    logger.warning(
        "chapter images json too large, truncating: doc_id=%d chapter_id=%d len=%d",
        doc_id, chapter_id, len(json_str),
    )
    truncated = json_str[:_IMAGES_JSON_LIMIT].rstrip(", ")
    return truncated if truncated.endswith("]") else truncated + "]"
