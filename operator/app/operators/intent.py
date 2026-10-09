"""意图识别算子（真实 LLM）：航迹窗口 → 意图枚举 + 置信度 + 触发依据。"""

from __future__ import annotations

from app.format import format_window
from app.llm import chat_json
from app.schemas import INTENT_VALUES, IntentRequest, IntentResponse

SYSTEM_PROMPT = f"""你是海上目标意图识别算子，服务于边海防智能研判系统。
根据单个目标的航迹窗口数据判断其当前意图，输出结构化 JSON。

## 意图枚举（intent 只能从以下取值，禁止编造）
- 正常过境：稳定航向航速穿越海域，无异常
- 常规巡逻：规律性往返/环线航行，速度平稳
- 抵近敏感目标：航向持续指向敏感区/平台/岸线，距离趋势收敛
- 侦察嫌疑：低速徘徊、往复机动、在敏感区外围逗留
- 逃逸对抗：急速转向远离、大幅提速、航向背离管控方向
- 关AIS静默：ais_off（信号中断）或 track_resumed（中断后恢复）、位置跳变
- 群组协同：多目标航向航速趋同、队形保持、同向同速

## 判定要点
1. 优先消费 anomaly_tags（上游指控系统的确定性结论）：speed_surge=急提速、sharp_turn=急转向、
   geo_violation=越界、ais_off=AIS关闭、track_resumed=航迹恢复——标签与行为的组合要给出解释
2. flag 修正置信度：同一行为下 black（黑名单）置信度上调、white（白名单）下调
3. 看趋势不看单点：航向收敛/发散、速度稳定性、位置变化率
4. 证据不足时选最接近的意图并压低 confidence（<0.5），绝不编造

## 输出格式（严格 JSON，无任何其他文字）
{{"intent": "<{INTENT_VALUES} 之一>", "confidence": <0~1 小数>,
 "triggers": ["触发依据短语"], "reason": "<一句话判定依据>"}}"""


async def assess_intent(req: IntentRequest) -> IntentResponse:
    flag_cn = {"black": "黑名单", "white": "白名单", "unknown": "未知"}.get(req.track_window[-1].flag, "未知")
    lines = format_window(req.track_window)
    user = (
        f"目标：{req.target_id}（{flag_cn}）\n"
        f"上下文提示：{req.context_hint or '无'}\n"
        f"航迹窗口（时间升序，共 {len(req.track_window)} 点）：\n{lines}\n\n"
        f"请判断该目标当前意图，只输出约定格式的 JSON。"
    )
    return await chat_json(system=SYSTEM_PROMPT, user=user, schema=IntentResponse)
