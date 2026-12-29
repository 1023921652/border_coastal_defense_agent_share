"""预制智能问答常量（v3 defense 下线后重写）。

前端按钮 → 直接 POST /v1/chat/completions（messages=[{"role":"user","content":prompt}]）。
不走 LLM 解释，省一次推理 + 避免歧义。

现有 3 条对应保留能力：文档检索（route_to_rag_search）与天气查询
（route_to_weather）。原 5 条态势/威胁类预设已随 defense 业务下线移除。

[临时裁剪] Q3（天气查询）已注释下线——route_to_weather 工具已从主控装配
裁剪（见 app/core/lifespan.py [临时裁剪] 标记），保留按钮会得到兜底回答。
"""
from __future__ import annotations

from typing import Final


PRESET_QUERIES: Final[list[dict[str, str]]] = [
    {
        "id": "Q1",
        "category": "rag",
        "label": "检索应急预案",
        "prompt": "检索知识库中的应急预案文档，汇总各等级响应流程与处置要点。",
        "suggested_route": "route_to_rag_search",
        "suggested_hint": "doc_filter=预案",
        "description": "知识库全文检索 + 要点汇总",
    },
    {
        "id": "Q2",
        "category": "rag",
        "label": "查边海防法规",
        "prompt": "搜索知识库中与边海防管理相关的法规条文，列出核心条款。",
        "suggested_route": "route_to_rag_search",
        "suggested_hint": "doc_filter=法规",
        "description": "法规文档检索 + 条款提炼",
    },
    # [临时裁剪] Q3 天气预制暂下线（route_to_weather 工具已注释；恢复 = 取消注释）
    # {
    #     "id": "Q3",
    #     "category": "weather",
    #     "label": "重点海域天气",
    #     "prompt": "查询经度 121.5 纬度 31.0 当前天气与未来 24 小时预报，并评估对海上巡逻的影响。",
    #     "suggested_route": "route_to_weather",
    #     "suggested_hint": "kind=current+forecast",
    #     "description": "经纬度天气 + 业务影响评估",
    # },
]


def get_preset_by_id(preset_id: str) -> dict[str, str] | None:
    """供 API 层校验 preset_id 用。"""
    for item in PRESET_QUERIES:
        if item["id"] == preset_id:
            return item
    return None
