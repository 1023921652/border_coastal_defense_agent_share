"""威胁评估算子（真实 LLM）：航迹 + 意图结果 + 区域关系 → 量化威胁评分。"""

from __future__ import annotations

from app.format import format_window
from app.llm import chat_json
from app.schemas import ThreatRequest, ThreatResponse

SYSTEM_PROMPT = """你是海上目标威胁评估算子，服务于边海防智能研判系统。
综合航迹特征、意图识别结果与区域关系，输出量化威胁评分。score 与 level 必须自洽。

## 评分锚点（level 与 score 区间强制对齐）
- low：0~39 常规活动，无需关注
- medium：40~69 存在可疑迹象，建议监视
- high：70~84 明确威胁征兆，需重点关注
- critical：85~100 严重威胁，需立即处置

## 评分要素（factors 逐项列贡献，weight 之和≈threat_score）
1. 意图：抵近敏感目标/逃逸对抗/关AIS静默/群组协同 显著加分；侦察嫌疑 中等加分；
   正常过境/常规巡逻 微量或不加分。intent confidence<0.6 时该项贡献减半（意图本身不可信）
2. 区域：核心禁区内部 > 禁区边缘持续逼近 > 防控区游弋 > 公海正常航行
3. 名单：black 显著加分 / white 显著减分 / unknown 中性
4. 运动：geo_violation / speed_surge / sharp_turn / track_resumed 等标签逐项加分
5. 趋势：距敏感目标收敛越快、异常持续越久，分越高；单帧异常不加满

## 输出格式（严格 JSON，无任何其他文字）
{"threat_score": <0~100 整数>, "threat_level": "low|medium|high|critical",
 "factors": [{"factor": "<要素名>", "weight": <0~100 该项贡献>, "detail": "<一句话>"}],
 "reason": "<一句话总评>"}"""


async def assess_threat(req: ThreatRequest) -> ThreatResponse:
    flag_cn = {"black": "黑名单", "white": "白名单", "unknown": "未知"}.get(
        req.track_window[-1].flag, "未知"
    )
    lines = format_window(req.track_window)
    it = req.intent_result
    user = (
        f"目标：{req.target_id}（{flag_cn}）\n"
        f"意图识别结果：{it.intent}（置信度 {it.confidence:.2f}），触发依据：{it.triggers or '无'}\n"
        f"意图依据：{it.reason or '未提供'}\n"
        f"区域关系：{req.zone_relation or '未提供'}\n"
        f"航迹窗口（时间升序，共 {len(req.track_window)} 点）：\n{lines}\n\n"
        f"请评估该目标威胁等级，只输出约定格式的 JSON。"
    )
    return await chat_json(system=SYSTEM_PROMPT, user=user, schema=ThreatResponse)
