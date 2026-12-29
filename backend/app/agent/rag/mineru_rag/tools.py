"""LangChain Tool 包装：让 agent 能调 MinerU RAG 检索。

三个 async @tool（与 document_rag/tools.py 同构）：
- mineru_simple_search：dense 单查询
- mineru_decomposed_search：LLM 拆分 + 多路并行
- mineru_fulltext_search：BM25

与 document_rag/tools 的差异：
- 返回的 chapter 含 tables / images（按 seq 升序，含 table_title / image_title）
- 格式化时把表格 markdown 一并塞进输出，让 LLM 能消费表格语义

v2 多租户：每个 @tool 入口先从 contextvar 取 enterprise_id；
TenantContextMissingError 必须 re-raise（与 defense @tool 约定一致，防系统 bug 被吞）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from langchain_core.messages import HumanMessage
from langchain_core.tools import tool

from app.agent.llm import get_llm_no_thinking
from app.core.config import settings
from app.agent.rag.mineru_rag.service import (
    afulltext_search,
    ahierarchical_search,
)
from app.agent.rag.schemas import MineruChapterOut, MineruSearchResult
from app.agent.tool._shared.exceptions import TenantContextMissingError
from app.core.tenant import get_current_tenant_id

logger = logging.getLogger(__name__)


def _resolve_eid() -> int:
    """从 contextvar 取 enterprise_id；缺失抛 TenantContextMissingError。

    @tool 调用栈：HTTP 入口（chat.py）包 with_tenant_context → agent.ainvoke
    → @tool 函数 → service（透传 eid）。本函数是 @tool 与 service 之间的桥。
    """
    eid = get_current_tenant_id()
    if eid is None or eid <= 0:
        raise TenantContextMissingError(
            "mineru_rag @tool requires tenant context; ensure with_tenant_context is set"
        )
    return eid


def _format_chapter(ch: MineruChapterOut) -> list[str]:
    """单章 → markdown 行（含表格 markdown、图片标注）。"""
    lines: list[str] = [f"### 章节《{ch.chapter_title}》"]
    lines.append(ch.chapter_text)
    for t in ch.tables:
        title = t.table_title or "(无标题)"
        lines.append(f"**表 {t.seq}：{title}**（页 {t.page_idx}）")
        if t.table_markdown:
            lines.append(t.table_markdown)
    # 此处仅仅打印了图片的元素据，没有从本地文件系统中返回原始图片的内容
    for im in ch.images:
        title = im.image_title or "(无标题)"
        lines.append(f"**图 {im.seq}：{title}**（页 {im.page_idx}，sha={im.image_sha}）")
    lines.append("")
    return lines


def _format_results(results: list[MineruSearchResult]) -> str:
    if not results:
        return "（MinerU RAG 检索未命中任何文档）"
    lines: list[str] = []
    for rank, r in enumerate(results, 1):
        lines.append(f"## Rank {rank}: 文档《{r.document_title}》")
        lines.append(f"- 相似度: {r.document_score:.4f}")
        lines.append("")
        for ch in r.chapters:
            lines.extend(_format_chapter(ch))
        lines.append("---")
    return "\n".join(lines)


# ==========================================
# 简单单查询
# ==========================================
@tool
async def mineru_simple_search(query: str) -> str:
    """检索单一对象的简单查询（MinerU 解析过的文档，含表格/图片）。

    适用：单一主题的事实/概念查询（如"某制度的考勤规则"）。
    不适用：多对象对比、多因素综合——请用 mineru_decomposed_search。

    输入：自然语言查询
    输出：最相关 2 篇文档（含2章节文本 + 表格 markdown + 图片路径）

    当用户询问与已上传文档（PDF/DOCX/PPTX/XLSX）相关问题时调用此工具。
    无关问题（闲聊、写代码、计算）不要调用。
    """
    logger.info("mineru_simple_search called: query=%r", query)
    # eid 缺失 = 系统级 bug，必须 re-raise（不进 try/except 的 fallback 字符串）
    eid = _resolve_eid()
    try:
        results = await ahierarchical_search(query, enterprise_id=eid)
    except TenantContextMissingError:
        raise
    except Exception as e:
        logger.exception("mineru_simple_search failed")
        return f"（MinerU RAG 检索失败: {type(e).__name__}: {e}）"
    logger.info(
        "mineru_simple_search done: query=%r hits=%d", query, len(results)
    )
    return _format_results(results)


# ==========================================
# BM25
# ==========================================
@tool
async def mineru_fulltext_search(query: str) -> str:
    """关键词 / 术语精确匹配（MinerU 文档）。基于 BM25 字面命中。

    适用：精确术语、型号、ID（如"ISO 27001"、"表一"、"第三章"）。
    不适用：语义/概念查询 → 用 mineru_simple_search。
    """
    logger.info("mineru_fulltext_search called: query=%r", query)
    eid = _resolve_eid()
    try:
        results = await afulltext_search(query, enterprise_id=eid)
    except TenantContextMissingError:
        raise
    except Exception as e:
        logger.exception("mineru_fulltext_search failed")
        return f"（MinerU BM25 检索失败: {type(e).__name__}: {e}）"
    logger.info(
        "mineru_fulltext_search done: query=%r hits=%d", query, len(results)
    )
    return _format_results(results)


# ==========================================
# 查询分解
# ==========================================
_DECOMPOSE_PROMPT = """你是一个查询简化助手。你的任务是将用户的复杂问题转换为更适合向量检索的形式。你可以采用以下两种策略（可以同时使用，也可以根据问题特征选择其一）：

1. **查询分解**：将原问题拆分为最多 __MAX_N__ 个独立、可直接检索的子问题，每个子问题聚焦原问题的某一个具体方面（如对比题拆成各个对象的独立提问）。
2. **回退生成**：将原问题抽象为一个更通用、更直接的回溯问题（back-off question），该问题侧重获取底层事实或限制条件，以便后续检索宽泛的背景知识。

输入复杂问题：__QUERY__

输出要求：
- 你**必须**返回一个合法的 JSON 对象，格式如下：
  ```json
  {
    "sub_questions": ["子问题1", "子问题2", "..."],
    "fallback_question": "回退问题字符串"
  }
  ```
- 如果某策略不适用，对应字段设为空数组（[]）或空字符串（""），但字段必须存在。

子问题数量不得超过 __MAX_N__ 个，且每个子问题应独立成句，避免相互依赖。

回退问题应尽可能简单、直接，聚焦于原问题背后的核心知识点。

不要添加任何解释、前后缀文字或 markdown 代码块标记（只输出纯 JSON）。
"""


async def _adecompose(query: str, max_n: int) -> tuple[list[str], str]:
    llm = get_llm_no_thinking()
    prompt = (
        _DECOMPOSE_PROMPT.replace("__MAX_N__", str(max_n)).replace("__QUERY__", query)
    )
    resp = await llm.ainvoke(
        [HumanMessage(content=prompt)],
        config={"callbacks": []},
    )
    raw = getattr(resp, "content", "") or ""
    m = re.search(r"\{.*}", raw, re.DOTALL)
    candidate = m.group(0) if m else raw.strip()
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        logger.warning("mineru decompose JSON parse failed; raw=%r", raw)
        return [], ""
    if not isinstance(data, dict):
        return [], ""
    raw_subs = data.get("sub_questions", []) or []
    if not isinstance(raw_subs, list):
        raw_subs = []
    sub_qs = [str(x).strip() for x in raw_subs if str(x).strip()][:max_n]
    fallback_q = str(data.get("fallback_question", "") or "").strip()
    return sub_qs, fallback_q


def _merge_results(result_lists: list[list[MineruSearchResult]]) -> list[MineruSearchResult]:
    """按 document_id 合并；最高分；chapters/sentence_hits 合并。"""
    merged: dict[int, MineruSearchResult] = {}
    for results in result_lists:
        for r in results:
            existing = merged.get(r.document_id)
            if existing is None:
                merged[r.document_id] = r.model_copy(deep=True)
                continue
            if r.document_score > existing.document_score:
                existing.document_score = r.document_score
            seen = {c.chapter_id for c in existing.chapters}
            for c in r.chapters:
                if c.chapter_id not in seen:
                    existing.chapters.append(c)
                    seen.add(c.chapter_id)
            seen_text = {h.chunk_text for h in existing.sentence_hits}
            for h in r.sentence_hits:
                if h.chunk_text not in seen_text:
                    existing.sentence_hits.append(h)
                    seen_text.add(h.chunk_text)
    return sorted(merged.values(), key=lambda r: r.document_score, reverse=True)

# 工具只传了租户，没有传具体的知识库，现在是指定租户下的全知识库查询
# ahierarchical_search支持传递category_ids 列表
@tool
async def mineru_decomposed_search(query: str) -> str:
    """复杂问题检索（MinerU 文档）：LLM 拆分子查询 + 回退问题，并行检索后合并。

    适用：多对象对比、多因素综合。
    不适用：单一对象简单问题（用 mineru_simple_search）。
    """
    logger.info("mineru_decomposed_search called: query=%r", query)
    eid = _resolve_eid()
    sub_queries, fallback_q = await _adecompose(query, settings.rag_max_subqueries)

    if not sub_queries and not fallback_q:
        logger.warning("mineru decompose failed; fallback to direct search")
        try:
            return _format_results(
                await ahierarchical_search(query, enterprise_id=eid)
            )
        except TenantContextMissingError:
            raise
        except Exception as e:
            return f"（MinerU RAG 检索失败: {type(e).__name__}: {e}）"

    queries_with_tag: list[tuple[str, str]] = [
        (sq, "sub_query") for sq in sub_queries
    ]
    if fallback_q:
        queries_with_tag.append((fallback_q, "fallback"))

    async def _safe_search(q: str, tag: str) -> list[MineruSearchResult]:
        try:
            return await ahierarchical_search(q, enterprise_id=eid)
        except TenantContextMissingError:
            raise
        except Exception:
            logger.exception("mineru %s search failed: %s", tag, q)
            return []

    batch = await asyncio.gather(*[_safe_search(q, tag) for q, tag in queries_with_tag])
    all_results = [r for r in batch if r]
    if not all_results:
        return "（MinerU 子查询与回退问题全部失败，无结果）"
    return _format_results(_merge_results(all_results))
