"""态势综合算子（确定性规则）：多目标研判矩阵 → 全局指数 + 战术简报。

global_index 三路加权（与 LLM 时代 prompt 权重一致）：
  0.5 × 最高威胁分 + 0.3 × min(20 × 高危目标数, 60) + 0.2 × 异常密度分
异常密度分 = 各 ok 目标 min(4, len(tags) + 2×geo_violation) 均值 × 25，cap 100
（geo_violation 计双倍——越界是最强异常信号）。降级目标全部排除。

focus_order：ok 目标按（等级降序，black 在前，分数降序，target_id 稳定序）。
summary 模板三态：高危 / 中危 / 平稳（+ 全降级兜底），值班员 3 秒读完。

铁律：纯函数、无 IO、同输入同输出。
"""

from __future__ import annotations

from app.schemas import SynthesisRequest, SynthesisResponse

_LEVEL_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_LEVEL_CN = {"low": "低危", "medium": "中危", "high": "高危", "critical": "严重"}
_FLAG_CN = {"black": "黑名单", "white": "白名单", "unknown": "未知"}

# 三路权重
_W_TOP, _W_HIGH, _W_ANOMALY = 0.5, 0.3, 0.2
_HIGH_CNT_UNIT, _HIGH_CNT_CAP = 20, 60
_ANOMALY_PER_TARGET_CAP = 4
_ANOMALY_SCALE = 25.0


def _anomaly_score(targets: list) -> float:
    """异常密度分：单目标 min(4, len(tags)+2×geo) 均值 ×25，cap 100。"""
    per = [
        min(
            _ANOMALY_PER_TARGET_CAP,
            len(t.anomaly_tags) + 2 * (1 if "geo_violation" in t.anomaly_tags else 0),
        )
        for t in targets
    ]
    return min(100.0, sum(per) / len(per) * _ANOMALY_SCALE)


def _focus_key(t) -> tuple:
    return (
        -_LEVEL_RANK.get(t.threat_level, 0),
        0 if t.flag == "black" else 1,
        -t.threat_score,
        t.target_id,
    )


def _summary(
    ok: list, top, high_cnt: int, global_index: int, degraded_cnt: int
) -> str:
    flag_cn = _FLAG_CN.get(top.flag, "未知")
    level_cn = _LEVEL_CN.get(top.threat_level, "低危")
    if high_cnt:
        s = (
            f"{top.target_id}（{flag_cn}）威胁 {top.threat_score} 分{level_cn}，{top.intent}；"
            f"高危目标 {high_cnt} 个，全域指数 {global_index}"
        )
    elif top.threat_score >= 40:
        s = (
            f"{top.target_id}（{flag_cn}）威胁 {top.threat_score} 分{level_cn}，{top.intent}；"
            f"无高危目标，全域指数 {global_index}"
        )
    else:
        s = f"态势平稳：{len(ok)} 目标在控，最高 {top.target_id} {top.threat_score} 分，全域指数 {global_index}"
    if degraded_cnt:
        s += f"；{degraded_cnt} 个目标研判降级"
    return s


def synthesize_situation_sync(req: SynthesisRequest) -> SynthesisResponse:
    ok = [t for t in req.targets if t.status == "ok"]
    degraded_cnt = len(req.targets) - len(ok)
    if not ok:
        return SynthesisResponse(
            global_index=0,
            summary=f"全域研判降级：{degraded_cnt} 个目标算子不可达，等待恢复",
            focus_order=[],
        )

    top_score = max(t.threat_score for t in ok)
    high_cnt = sum(
        1
        for t in ok
        if _LEVEL_RANK.get(t.threat_level, 0) >= _LEVEL_RANK["high"]
    )
    anomaly = _anomaly_score(ok)
    global_index = round(
        _W_TOP * top_score
        + _W_HIGH * min(_HIGH_CNT_UNIT * high_cnt, _HIGH_CNT_CAP)
        + _W_ANOMALY * anomaly
    )

    focus = sorted(ok, key=_focus_key)
    top = focus[0]
    return SynthesisResponse(
        global_index=global_index,
        summary=_summary(ok, top, high_cnt, global_index, degraded_cnt),
        focus_order=[t.target_id for t in focus],
    )


async def synthesize_situation(req: SynthesisRequest) -> SynthesisResponse:
    return synthesize_situation_sync(req)
