"""route_to_rag_search 对外暴露的 @tool —— 主 agent 调用入口。"""
from __future__ import annotations

import logging
from typing import Optional

from langchain_core.tools import tool

from app.agent.subagent.rag_search.exceptions import RagSearchError
from app.agent.subagent.rag_search.service import ainvoke_rag_search

logger = logging.getLogger(__name__)


@tool
async def route_to_rag_search(
    question: str,
    doc_filter: Optional[list[str]] = None,
) -> str:
    """文档检索：从应急预案 / 法规 / 技术文档知识库检索相关段落。

    内层 agent 自主决定调哪个具体工具（mineru_decomposed/simple/fulltext 3 个），
    返回 markdown 引用 + 相关度评估。

    适用场景：
    - 用户 /rag 开头指令："/rag 反无人机预案" → question="反无人机预案"
    - 自然语言检索："查找反无人机相关预案" → question="反无人机预案"
    - 关键词检索："搜索 X 型雷达技术文档" → question="X 型雷达"
    - 法规条款："海上交通管理法规第三章" → question="海上交通管理法规 第三章"
    - 任意"查文档/搜预案/检索条款"需求

    不适用场景：
    - 情报数据查询（目标/防区/设备）→ route_to_intel_query
    - 威胁评估 → route_to_threat_assessment
    - 应急响应方案生成（需要载体 + 预案匹配）→ route_to_emergency_response
    - 天气查询 → route_to_weather

    参数：
        question: 用户检索问题（必填，自然语言或关键词均可）
        doc_filter: 文档名前缀过滤（可选，如 ["反无人机", "海上交通"] 限定检索范围）

    返回：Markdown 检索结果（最多 5 条，含来源/关键条款/相关度）。
          如未检索到，返回"未检索到相关文档"。
    """
    logger.info(
        "route_to_rag_search called: question=%.100s filter=%s",
        question, doc_filter,
    )
    try:
        result_md = await ainvoke_rag_search(question, doc_filter)
    except RagSearchError as e:
        logger.warning(
            "rag search failed: code=%s detail=%s",
            e.error_code, e.detail,
        )
        return f"⚠️ 文档检索失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:
        logger.exception(
            "unexpected error in route_to_rag_search question=%.100s",
            question,
        )
        return f"⚠️ 文档检索失败 [RS_UNKNOWN]：{type(e).__name__}: {e}"

    logger.info(
        "route_to_rag_search done: question=%.100s (output len=%d)",
        question, len(result_md),
    )
    return result_md
