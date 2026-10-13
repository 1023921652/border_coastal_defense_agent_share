"""方案生成算子（规则模板，无 LLM）：按威胁等级查表返回处置建议。

两个入口共用 _COA_TABLE 四档模板：
- build_coa       单目标版（/v1/operators/coa，契约冻结）
- build_coa_card  态势级版（/v1/operators/coa-card，P0 处置方案链路）：
                  全局行动按 priority 取档 + 每目标独立查表
"""

from __future__ import annotations

from app.schemas import (
    CoaCardRequest,
    CoaCardResponse,
    CoaCardTarget,
    CoaCardTargetCoa,
    CoaRequest,
    CoaResponse,
)

_COA_TABLE: dict[str, CoaResponse] = {
    "low": CoaResponse(
        actions=[
            "保持例行监视，纳入常规巡逻覆盖",
            "记录航迹基线，作为后续行为比对参考",
        ],
        constraints=["不占用执法兵力", "不主动示警，避免打草惊蛇"],
    ),
    "medium": CoaResponse(
        actions=[
            "提升监视等级：光电/雷达持续跟踪，每 5 分钟更新研判",
            "通知就近巡逻力量知悉该目标动态",
            "核查历史航迹与同伙目标关联",
        ],
        constraints=["保持隐蔽观察，不开启示警通信", "跨区域时同步相邻值守单元"],
    ),
    "high": CoaResponse(
        actions=[
            "立即派遣就近执法力量前出查证",
            "开启全要素跟踪：光电锁定 + 通信监听 + 航迹预测",
            "通知敏感目标（平台/岸段）加强戒备",
            "向上级指挥所上报目标研判卡片",
        ],
        constraints=["保持安全距离，先查证后处置", "全程留证（录像/航迹存档）", "未获授权不得使用强制手段"],
    ),
    "critical": CoaResponse(
        actions=[
            "启动应急预案：多力量合成围控（海警前出 + 岸基雷达 + 无人机伴飞）",
            "实施通信警告喊话，要求立即停船接受检查",
            "锁定证据链：全程录像 + 航迹司法存证 + 关联目标同步取证",
            "同步上报上级指挥所，申请更高层级处置授权",
        ],
        constraints=[
            "严格执行交战规则（ROE），强制手段须授权",
            "确保我方人员安全优先",
            "保留劝离窗口，避免过度升级",
        ],
    ),
}


def _target_actions(target_id: str, threat_level: str) -> CoaResponse:
    """单目标查表（build_coa / build_coa_card 共用）；返回带目标前缀的个性化条目。"""
    template = _COA_TABLE[threat_level]
    return CoaResponse(
        actions=[f"[{target_id}] {a}" for a in template.actions],
        constraints=template.constraints,
    )


def build_coa(req: CoaRequest) -> CoaResponse:
    resp = _target_actions(req.target_id, req.threat_level)
    if req.zone:
        resp.actions.insert(0, f"处置区域：{req.zone}")
    return resp


# priority → 全局行动档位（P0 按 critical 档响应，余类推）
_PRIORITY_TO_LEVEL: dict[str, str] = {"P0": "critical", "P1": "high", "P2": "medium"}


def build_coa_card(req: CoaCardRequest) -> CoaCardResponse:
    """态势级方案：全局行动 + 分目标处置 + 全局约束（确定性规则，无 LLM）。

    全局首条拼态势概要（headline + 全域指数），供值班指挥员快速定位上下文；
    单目标复用 _COA_TABLE 档位（black 名单目标升一档，floor/cap 夹紧）。
    """
    level = _PRIORITY_TO_LEVEL[req.priority]
    overall = list(_COA_TABLE[level].actions)
    head = f"态势 {req.situation_id}"
    if req.headline:
        head += f"：{req.headline}"
    overall.insert(0, f"{head}（全域指数 {req.global_index}/100，档位 {req.priority}）")

    per_target: list[CoaCardTargetCoa] = []
    for t in req.targets:
        t_level = _escalate_for_black(t)
        resp = _target_actions(t.target_id, t_level)
        if t.intent:
            resp.actions.insert(0, f"意图研判：{t.intent}")
        per_target.append(CoaCardTargetCoa(
            target_id=t.target_id,
            actions=resp.actions,
            constraints=resp.constraints,
        ))

    return CoaCardResponse(
        overall=overall,
        per_target=per_target,
        constraints=list(_COA_TABLE[level].constraints),
    )


_LEVEL_ORDER = ["low", "medium", "high", "critical"]


def _escalate_for_black(t: CoaCardTarget) -> str:
    """黑名单目标处置档位升一档（low→medium→high→critical，critical 封顶）。"""
    base = t.threat_level if t.threat_level in _LEVEL_ORDER else "low"
    if t.flag != "black":
        return base
    return _LEVEL_ORDER[min(_LEVEL_ORDER.index(base) + 1, len(_LEVEL_ORDER) - 1)]
