"""意图识别算子（确定性规则）：航迹窗口 → 意图枚举 + 置信度 + 触发依据。

有序决策表，首条命中即出。置信度分档与 backend Gate「意图突变」事件的
0.7 置信度门耦合：直接证据路径（规则 1-3）基础值 ≥0.78 保证事件可触发；
运动学推断路径（规则 4-5）压在 0.55-0.78 防误报（侦察嫌疑通常只记账不推送）。

「群组协同」无证据路径：单目标窗口无群体信息，本算子永不输出该意图，
待上游提供群体标签后再扩展决策表。

铁律：纯函数、无 IO、同输入同输出。
"""

from __future__ import annotations

from app.operators.features import SHARP_TURN_DEG, WindowFeatures, extract_features
from app.schemas import IntentRequest, IntentResponse

# ---- 决策表置信度常量（测试锚点，改值须同步 tests/test_operators.py）----
_AIS_BASE, _AIS_BONUS, _AIS_CAP = 0.80, 0.15, 0.95      # 规则1 关AIS静默
_GEO_BASE, _GEO_BONUS, _GEO_CAP = 0.82, 0.13, 0.95      # 规则2 抵近(越界)
_CPA_CONF = 0.78                                          # 规则3 抵近(CPA告警)
_FLEE_BASE, _FLEE_BONUS, _FLEE_CAP = 0.65, 0.13, 0.78    # 规则4 逃逸对抗
_RECON_BASE, _RECON_LOITER_W, _RECON_TURN_W, _RECON_CAP = 0.55, 0.13, 0.01, 0.68  # 规则5 侦察嫌疑
_PATROL_CONF = 0.85                                       # 规则6 常规巡逻
_TRANSIT_CONF, _TRANSIT_BLACK_CONF = 0.78, 0.60           # 规则7 正常过境
_FLAG_DELTA = {"black": 0.05, "white": -0.05}             # 名单修正
_CONF_CAP, _CONF_FLOOR = 0.98, 0.30

# 侦察嫌疑的低速/徘徊门槛
_RECON_SOG_KN = 8.0
_RECON_LOITER_MIN = 0.5
_RECON_MIN_N = 10
_RECON_SHARP_CNT = 3


def _pct(ratio: float) -> str:
    return f"{ratio * 100:.0f}%"


def _decide(f: WindowFeatures) -> tuple[str, float, list[str], str]:
    """按决策表顺序判定，返回 (intent, confidence, triggers, reason)。"""
    flag = f.latest_flag

    # 规则 1：AIS 信号中断 → 关AIS静默（直接证据，最高优先）
    if f.has("ais_off"):
        persist = min(1.0, f.ratio("ais_off") * 2)
        conf = min(_AIS_CAP, _AIS_BASE + _AIS_BONUS * persist)
        triggers = [f"ais_off 标签覆盖 {_pct(f.ratio('ais_off'))}（{f.n} 点窗口）"]
        if f.has("track_resumed"):
            triggers.append("track_resumed：中断后信号恢复")
        still = "最近仍在静默" if f.in_recent("ais_off") else "已恢复发射"
        reason = (
            f"AIS 中断标签覆盖 {_pct(f.ratio('ais_off'))}，{still}，判定关AIS静默"
        )
        return "关AIS静默", conf, triggers, reason

    # 规则 2：越界 → 抵近敏感目标（直接证据）
    if f.has("geo_violation"):
        persist = min(1.0, f.ratio("geo_violation") * 2)
        conf = min(_GEO_CAP, _GEO_BASE + _GEO_BONUS * persist)
        triggers = [f"geo_violation 标签覆盖 {_pct(f.ratio('geo_violation'))}（{f.n} 点窗口）"]
        still = "当前仍在越界" if f.in_recent("geo_violation") else "曾越界、目前已离开红线"
        if still.startswith("当前"):
            triggers.append(f"最近点仍带 geo_violation（{still}）")
        reason = f"越界标签持续覆盖 {_pct(f.ratio('geo_violation'))}，{still}，判定抵近敏感目标"
        return "抵近敏感目标", conf, triggers, reason

    # 规则 3：CPA 告警 → 抵近敏感目标（直接证据）
    if f.has("cpa_alarm"):
        triggers = [f"cpa_alarm 标签出现（覆盖 {_pct(f.ratio('cpa_alarm'))}）"]
        if f.in_recent("cpa_alarm"):
            triggers.append("最近点仍处 CPA 告警状态")
        reason = f"与敏感目标最近会遇距离告警（覆盖 {_pct(f.ratio('cpa_alarm'))}），判定抵近敏感目标"
        return "抵近敏感目标", _CPA_CONF, triggers, reason

    # 规则 4：急提速 + 急转向（黑名单或持续异常）→ 逃逸对抗（运动学推断）
    if f.has("speed_surge") and f.has("sharp_turn") and (
        flag == "black"
        or (f.ratio("speed_surge") > 0.3 and f.ratio("sharp_turn") > 0.3)
    ):
        persist = min(1.0, (f.ratio("speed_surge") + f.ratio("sharp_turn")) / 2)
        conf = min(_FLEE_CAP, _FLEE_BASE + _FLEE_BONUS * persist)
        triggers = [
            f"speed_surge 覆盖 {_pct(f.ratio('speed_surge'))}，峰值 {f.sog_max:.1f} 节",
            f"sharp_turn 覆盖 {_pct(f.ratio('sharp_turn'))}，单步最大转向 {f.max_turn_deg:.0f}°",
        ]
        if flag == "black":
            triggers.append("黑名单目标（flag=black）")
        reason = (
            f"急提速（峰值 {f.sog_max:.1f} 节）伴随急转向"
            f"（最大 {f.max_turn_deg:.0f}°、计 {f.sharp_turn_cnt} 次），判定逃逸对抗"
        )
        return "逃逸对抗", conf, triggers, reason

    # 规则 5：低速徘徊 或 反复急转 → 侦察嫌疑（运动学推断，置信度压低防误报）
    loitering = (
        f.loiter_index > _RECON_LOITER_MIN
        and f.sog_mean < _RECON_SOG_KN
        and f.n >= _RECON_MIN_N
        and flag != "white"
    )
    if loitering or f.sharp_turn_cnt >= _RECON_SHARP_CNT:
        conf = min(
            _RECON_CAP,
            _RECON_BASE
            + _RECON_LOITER_W * min(1.0, f.loiter_index)
            + _RECON_TURN_W * min(f.sharp_turn_cnt, 5),
        )
        triggers = []
        if loitering:
            triggers.append(
                f"徘徊指数 {f.loiter_index:.2f}（>0.5），均速 {f.sog_mean:.1f} 节（<8）"
            )
        if f.sharp_turn_cnt >= _RECON_SHARP_CNT:
            triggers.append(f"窗口内急转 {f.sharp_turn_cnt} 次（≥{_RECON_SHARP_CNT}）")
        reason = (
            f"低速徘徊（指数 {f.loiter_index:.2f}、均速 {f.sog_mean:.1f} 节）"
            f"伴 {f.sharp_turn_cnt} 次急转，判定侦察嫌疑"
        )
        return "侦察嫌疑", conf, triggers, reason

    # 规则 6：白名单 + 无异常标签 + 机动平缓 → 常规巡逻
    if flag == "white" and not f.tags_all and f.max_turn_deg < SHARP_TURN_DEG:
        reason = (
            f"白名单目标，窗口无异常标签，最大单步转向 {f.max_turn_deg:.0f}°（<{SHARP_TURN_DEG:.0f}°），"
            "判定常规巡逻"
        )
        return "常规巡逻", _PATROL_CONF, ["白名单且无异常标签", "机动平缓"], reason

    # 规则 7：默认 → 正常过境（black 无任何异常标签时压低置信度：行为正常但身份存疑）
    if flag == "black" and not f.tags_all:
        reason = f"黑名单目标但窗口无异常标签（均速 {f.sog_mean:.1f} 节），暂判正常过境"
        return "正常过境", _TRANSIT_BLACK_CONF, [], reason
    reason = f"航向航速平稳（均速 {f.sog_mean:.1f} 节、最大转向 {f.max_turn_deg:.0f}°），判定正常过境"
    return "正常过境", _TRANSIT_CONF, [], reason


async def assess_intent(req: IntentRequest) -> IntentResponse:
    f = extract_features(req.track_window)
    intent, conf, triggers, reason = _decide(f)
    conf += _FLAG_DELTA.get(f.latest_flag, 0.0)
    conf = max(_CONF_FLOOR, min(_CONF_CAP, conf))
    return IntentResponse(
        intent=intent,          # type: ignore[arg-type]  # 决策表只产出 INTENT_VALUES 内的字面量
        confidence=round(conf, 2),
        triggers=triggers,
        reason=reason,
    )
