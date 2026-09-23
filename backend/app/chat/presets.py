"""预制智能问答常量（P1 新增）。

前端按钮 → 直接 POST /v1/chat/completions（messages=[{"role":"user","content":prompt}]）。
不走 LLM 解释，省一次推理 + 避免歧义。

5 条对应需求 F：「查询当前威胁预警」「智能汇总各管控区态势」「设备状态总数量」
「分析海空目标活动」「汇总全域预警数量统计」。

注：每条 suggested_route=route_to_situation，配合主 agent SYSTEM_PROMPT 的 B0 段
确保走聚合子代理（而非串行 route_to_intel_query）。
"""
from __future__ import annotations

from typing import Final


PRESET_QUERIES: Final[list[dict[str, str]]] = [
    {
        "id": "Q1",
        "category": "threat",
        "label": "当前高威胁目标",
        "prompt": (
            "查询当前威胁预警，自动筛选并列出全部高威胁目标（critical 与 high 等级），"
            "含目标类型、防区、威胁分。"
        ),
        "suggested_route": "route_to_situation",
        "suggested_hint": "since_hours=24 level=high",
        "description": "近 24h 威胁评估汇总 + 按等级筛选",
    },
    {
        "id": "Q2",
        "category": "situation",
        "label": "全域态势概况",
        "prompt": (
            "智能汇总各管控区、缓冲区全域态势概况（目标总数、三域分布、"
            "威胁等级分布、设备在线率）。"
        ),
        "suggested_route": "route_to_situation",
        "suggested_hint": "",
        "description": "单次聚合查询拿全域态势",
    },
    {
        "id": "Q3",
        "category": "device",
        "label": "设备状态汇总",
        "prompt": (
            "统计前端感知设备、无人协同装备总数量及实时运行状态"
            "（按类型/防区在线率，含心跳超时清单）。"
        ),
        "suggested_route": "route_to_situation",
        "suggested_hint": "",
        "description": "全网设备在线率 + 故障清单",
    },
    {
        "id": "Q4",
        "category": "anomaly",
        "label": "海空目标活动",
        "prompt": (
            "分析当前海面与低空域目标活动情况，甄别异常目标与潜在安全威胁"
            "（含异常特征、威胁等级）。"
        ),
        "suggested_route": "route_to_situation",
        "suggested_hint": "since_hours=24 domain=vessel",
        "description": "异常目标清单 + 三域对比",
    },
    {
        "id": "Q5",
        "category": "alert",
        "label": "全域预警统计",
        "prompt": "汇总全域所有目标数据、各等级预警数量统计结果（按等级/防区双维度）。",
        "suggested_route": "route_to_situation",
        "suggested_hint": "since_hours=24",
        "description": "全域威胁评估统计",
    },
]


def get_preset_by_id(preset_id: str) -> dict[str, str] | None:
    """供 API 层校验 preset_id 用。"""
    for item in PRESET_QUERIES:
        if item["id"] == preset_id:
            return item
    return None
