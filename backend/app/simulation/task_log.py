"""任务执行过程日志生成器（指控平台模拟件，纯函数、确定性）。

业务背景：任务终结闭环中，智能体平台凭 situation_id 回调指控平台拉取
该态势关联任务的执行过程日志（``GET /api/v3/simulation/task-log``），
交由文书与报告生成智能体产出任务简报。本模块模拟「其他指控系统」的
日志响应——**字段尽量多**（执行记录全维度），数据由态势卡片真实数据
+ situation_id 确定性种子构造：同卡同 id 多次拉取结果恒一致（可重放），
不同态势/轮次自然产出差异数据（贴剧本语义：主要威胁目标被拦截处置、
次要目标监控通过）。

不做任何 IO（无网络/DB/时钟随机）——时间基准取卡片 generated_at，
随机量全部来自 random.Random(sid 种子)，保证确定性。
"""
from __future__ import annotations

import random
from datetime import datetime

# 参与单元池（与想定知识库装备语义对齐；纯静态文案，不依赖 IO）
_UNIT_POOL: tuple[tuple[str, str], ...] = (
    ("USV-01", "无人拦截艇"),
    ("USV-02", "无人拦截艇"),
    ("UAV-01", "侦察无人机"),
    ("光电跟踪组", "岸基光电"),
    ("雷达观通站", "岸基雷达"),
    ("海警巡逻艇 1201", "海警执法船"),
)

_COMMANDERS = ("值班主任 王海", "值班参谋 李明", "值班参谋 赵洋")


def _fmt_ts(base: datetime, offset_s: int) -> str:
    """基准时刻 + 秒偏移 → ISO 字符串（简单确定性，无时区运算）。"""
    from datetime import timedelta

    return (base + timedelta(seconds=offset_s)).isoformat()


def _primary_target(targets: list[dict]) -> dict | None:
    """威胁指数最高的目标 = 主要处置对象；空列表返 None。"""
    if not targets:
        return None
    return max(
        targets, key=lambda t: float(t.get("threat_index") or 0)
    )


def build_task_log(situation_id: str, card: dict) -> dict:
    """态势卡片 → 模拟任务执行过程日志（确定性富字段）。

    :param situation_id: 态势 id（1~999 纯数字字符串）
    :param card: situation_cards.card_json（targets/priority/headline/
        generated_at 等研判链产出字段）
    :return: 日志体（顶层 11 键，见模块 docstring）；调用方保证 card 非空。
    """
    # 确定性种子：同 sid 同卡恒一致
    rng = random.Random(f"tasklog:{situation_id}:{card.get('generated_at', '')}")
    targets = list(card.get("targets") or [])
    primary = _primary_target(targets)
    primary_tid = (primary or {}).get("tid", "T-??")
    primary_name = (primary or {}).get("name", "不明目标")

    # 时间基准：卡片生成时刻（ISO 字符串容错解析，失败回退 epoch 0 → 偏移量自然）
    try:
        base = datetime.fromisoformat(str(card.get("generated_at")))
    except (TypeError, ValueError):
        base = datetime(2026, 1, 1)

    duration_s = rng.randint(900, 1500)
    task_id = f"TASK-{situation_id}-{rng.randint(100, 999)}"

    # ---- 1. task 头 ----
    participating = [
        {"unit": uid, "role": role}
        for (uid, role) in (
            _UNIT_POOL[: min(len(_UNIT_POOL), 3 + len(targets))]
        )
    ]
    task_head = {
        "task_id": task_id,
        "situation_id": situation_id,
        "task_name": f"态势 {situation_id} 处置任务（{card.get('headline', '')}）",
        "task_type": "海上态势处置",
        "priority": card.get("priority", "P2"),
        "started_at": _fmt_ts(base, 0),
        "completed_at": _fmt_ts(base, duration_s),
        "duration_s": duration_s,
        "commander": rng.choice(_COMMANDERS),
        "participating_units": participating,
        "ao": "东海某重点海域（禁航区外围）",
    }

    # ---- 2. outcome ----
    result = "success" if rng.random() > 0.25 else "partial"
    target_results = []
    for t in targets:
        is_primary = t.get("tid") == primary_tid
        if is_primary:
            target_results.append({
                "tid": t.get("tid"),
                "name": t.get("name", ""),
                "intent_label": t.get("intent_label", "未知"),
                "disposition": "梯次拦截+抵近查证",
                "result": "拦截成功" if result == "success" else "部分成功（目标减速受控）",
                "elapsed_s": rng.randint(240, 480),
                "force_level": "低烈度（软杀伤引导+硬拦截威慑）",
            })
        else:
            target_results.append({
                "tid": t.get("tid"),
                "name": t.get("name", ""),
                "intent_label": t.get("intent_label", "未知"),
                "disposition": "持续监视",
                "result": "监控通过（未越禁航区）",
                "elapsed_s": duration_s,
                "force_level": "无武力",
            })
    outcome = {
        "result": result,
        "summary": (
            f"主要威胁目标 {primary_tid}（{primary_name}）经梯次处置被有效控制，"
            + ("任务全流程闭环，无我方损伤。"
               if result == "success"
               else "目标一度进入警告区后受控离开，处置基本达成。")
        ),
        "target_results": target_results,
        "friendly_damage": "无",
        "collateral_risk": "低",
    }

    # ---- 3. execution_timeline（发现→定级→方案→下发→拦截→查证→终结） ----
    timeline = [
        {"t_offset_s": 0, "actor": "雷达观通站", "action": f"发现目标 {primary_tid}（无AIS信号，高速逼近）",
         "result": "成功", "note": "雷达+光电交叉确认"},
        {"t_offset_s": rng.randint(20, 60), "actor": "智能体平台", "action": "意图研判与威胁评估完成",
         "result": "成功", "note": f"定级 {card.get('priority', 'P2')}"},
        {"t_offset_s": rng.randint(80, 140), "actor": "智能体平台", "action": "处置方案生成并推送指挥员",
         "result": "成功", "note": "软杀伤+硬拦截两层梯次"},
        {"t_offset_s": rng.randint(150, 210), "actor": "指挥调度中心", "action": "指挥员审定方案，任务下达",
         "result": "成功", "note": "参与单元收到行动指令"},
        {"t_offset_s": rng.randint(220, 320), "actor": "USV-01", "action": f"前出封堵 {primary_tid} 航线",
         "result": "成功", "note": "航线封堵拦截战术"},
        {"t_offset_s": rng.randint(330, 460), "actor": "USV-02", "action": f"S形机动压缩 {primary_tid} 机动空间",
         "result": "成功" if result == "success" else "部分成功", "note": "目标航速明显下降"},
        {"t_offset_s": rng.randint(470, 620), "actor": "UAV-01", "action": f"抵近成像侦察 {primary_tid}",
         "result": "成功", "note": "获取船体特征影像证据"},
        {"t_offset_s": rng.randint(640, 800), "actor": "海警巡逻艇 1201", "action": "抵近查证与警告驱离",
         "result": "成功", "note": "目标转向离开禁航区"},
        {"t_offset_s": duration_s, "actor": "指控平台", "action": "现场态势终结判定，任务结束通知下发",
         "result": "成功", "note": f"关联态势 {situation_id}"},
    ]

    # ---- 4. target_behavior（关键机动，对齐剧本断点语义） ----
    behavior = []
    for t in targets:
        is_primary = t.get("tid") == primary_tid
        behavior.append({
            "tid": t.get("tid"),
            "name": t.get("name", ""),
            "maneuvers": (
                [
                    {"t_offset_s": rng.randint(0, 120), "type": "加速",
                     "detail": f"航速提至 {rng.randint(28, 33)} 节直逼禁航区"},
                    {"t_offset_s": rng.randint(200, 350), "type": "机动规避",
                     "detail": "连续转向规避拦截艇封堵航线"},
                    {"t_offset_s": rng.randint(400, 600), "type": "减速受控",
                     "detail": f"航速降至 {rng.randint(5, 10)} 节，转向驶离"},
                ]
                if is_primary
                else [
                    {"t_offset_s": rng.randint(0, 300), "type": "正常过境",
                     "detail": "保持航线航速稳定通过监视区"},
                ]
            ),
        })

    # ---- 5. comms_log ----
    comms_log = [
        {"t_offset_s": rng.randint(0, 30), "from": "雷达观通站", "to": "指控平台",
         "channel": "数据链", "message": f"新增不明海上目标 {primary_tid}，无AIS"},
        {"t_offset_s": rng.randint(150, 220), "from": "指控平台", "to": "各参战单元",
         "channel": "指挥网", "message": "处置任务下达，按方案梯次展开"},
        {"t_offset_s": rng.randint(230, 330), "from": "USV-01", "to": "指控平台",
         "channel": "数据链", "message": "已占据封堵阵位"},
        {"t_offset_s": rng.randint(430, 560), "from": "UAV-01", "to": "指控平台",
         "channel": "情报网", "message": "成像侦察完成，目标特征入库比对"},
        {"t_offset_s": duration_s - rng.randint(10, 60), "from": "指控平台", "to": "智能体平台",
         "channel": "HTTP GET", "message": f"任务结束通知（situation_id={situation_id}）"},
    ]

    # ---- 6. sensor_events ----
    sensor_events = [
        {"t_offset_s": rng.randint(0, 40), "sensor": "岸基雷达", "event": "目标录取",
         "confidence": 0.98},
        {"t_offset_s": rng.randint(60, 150), "sensor": "AIS 接收机", "event": "AIS 信号缺失告警",
         "confidence": 1.0},
        {"t_offset_s": rng.randint(300, 500), "sensor": "光电跟踪", "event": "目标锁定",
         "confidence": 0.95},
        {"t_offset_s": rng.randint(500, 700), "sensor": "无人机成像", "event": "影像证据获取",
         "confidence": 0.92},
    ]

    # ---- 7. resource_consumption ----
    resource_consumption = [
        {"unit": "USV-01", "kind": "无人拦截艇", "used": rng.randint(1, 2), "magazine": 4,
         "note": "航线封堵拦截批次"},
        {"unit": "USV-02", "kind": "无人拦截艇", "used": rng.randint(1, 2), "magazine": 4,
         "note": "S形压缩机动批次"},
        {"unit": "UAV-01", "kind": "侦察无人机", "used": 1, "magazine": 6,
         "note": "抵近成像侦察架次"},
    ]

    # ---- 8. alerts ----
    alerts = [
        {"t_offset_s": rng.randint(0, 60), "level": "高",
         "content": f"{primary_tid} 无AIS高速逼近禁航区"},
        {"t_offset_s": rng.randint(150, 300), "level": "中",
         "content": f"{primary_tid} 进入预警线，触发拦截预案"},
        {"t_offset_s": rng.randint(600, 800), "level": "解除",
         "content": f"{primary_tid} 已受控驶离，警报解除"},
    ]

    # ---- 9. kpis ----
    kpis = {
        "detection_to_assess_s": rng.randint(20, 60),
        "assess_to_plan_s": rng.randint(40, 90),
        "plan_to_intercept_s": rng.randint(180, 320),
        "intercept_success_rate": 1.0 if result == "success" else 0.8,
        "decision_delay_avg_s": rng.randint(8, 25),
        "sensor_coverage_pct": rng.randint(86, 99),
        "comms_reliability_pct": rng.randint(95, 100),
    }

    # ---- 10. deviations ----
    deviations = (
        []
        if result == "success"
        else [{
            "t_offset_s": rng.randint(250, 400),
            "type": "目标机动偏离预案",
            "detail": f"{primary_tid} 规避转向超出预案包线，第二梯次临机调整阵位",
            "impact": "拦截耗时增加约 60s",
        }]
    )

    # ---- 11. weather ----
    weather = {
        "sea_state": rng.randint(2, 4),
        "wind": f"{rng.choice(['东北', '东', '东南'])}风 {rng.randint(4, 8)} 级",
        "visibility_km": rng.randint(5, 12),
        "daypart": "昼间",
    }

    return {
        "task": task_head,
        "outcome": outcome,
        "execution_timeline": timeline,
        "target_behavior": behavior,
        "comms_log": comms_log,
        "sensor_events": sensor_events,
        "resource_consumption": resource_consumption,
        "alerts": alerts,
        "kpis": kpis,
        "deviations": deviations,
        "weather": weather,
    }
