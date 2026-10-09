"""方案生成算子（规则模板，无 LLM）：按威胁等级查表返回处置建议。

阶段四「方案生成智能体」上线前的占位实现；契约已冻结（actions + constraints），
后续换 LLM 实现时 backend 调用方零改动。
"""

from __future__ import annotations

from app.schemas import CoaRequest, CoaResponse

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


def build_coa(req: CoaRequest) -> CoaResponse:
    template = _COA_TABLE[req.threat_level]
    # 模板按目标个性化：目标 ID 与区域名拼进行动文案（浅拷贝，不污染表）
    actions = [f"[{req.target_id}] {a}" for a in template.actions]
    if req.zone:
        actions.insert(0, f"处置区域：{req.zone}")
    return CoaResponse(actions=actions, constraints=template.constraints)
