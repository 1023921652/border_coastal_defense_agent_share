# uv run python app/tests/test/stress_situation.py
"""态势链路压测脚本（自包含，零生产代码依赖）。

链路复刻（借鉴 backend/app/agent/subagent/maritime/graph.py 研判链的
assemble→analyze_node 段，逻辑同 backend 态势生成智能体 situation_agent）：

    确定性目标工厂（N 个敌方目标）
      → POST /api/v1/operators/assess_situation（态势装配算子，唯一算子调用）
      → 材料构造（复刻 situation_agent user 材料格式化，**不截断全量注入**）
      → LLM 三源·create_agent 智能体 + InMemorySaver checkpoint（借鉴
        situation_agent：tools=[] + system_prompt 静态注入，同组合多轮共
        thread 跨轮记忆累积——LLM 凭历轮 (材料, 结论) 对产出轮间变化/
        前兆预警；InMemorySaver 进程内，每运行 thread 全新零残留。
        token_plan / deepseek 官方禁推理；bigmodel 智谱 coding 端点实测
        无法禁思考、配最低强度 enabled+low——LLM 段耗时含 ~180 思考 token）
      → 输出解析（复刻 _parse_card_text 四步链）
      → 追加式 Markdown 压测报告

铁律：
- **不 import 任何 app.* 生产代码**（仅借鉴，schema/prompt/材料格式手工复刻，
  脚本文件名 stress_ 前缀保证 pytest 不收集）；`uv run python` 直跑不经 conftest
- **计时口径（用户裁定）**：单轮总耗时 = LLM 段（ainvoke 发起→输出完成）
  单独计时；算子调用/目标构造/材料构造/结果解析均在计时窗口外
- **多源测试数据一致**：目标工厂纯函数零随机 + 算子确定性纯函数 + 材料
  时间戳固定占位 → 三源材料字节级一致
- 上下文超限 → 终端醒目提示并跳过该源该组合剩余轮（超限是确定性的）

运行（backend 目录）：
    uv run python app/tests/test/stress_situation.py

多组合测试：改下方「配置区」常量（MODEL_SOURCES / TARGET_COUNTS /
REPEATS_PER_COMBO）后重跑；报告按运行追加，历史数据保留。
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
import openai
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, ValidationError

# Windows 终端中文输出兜底（GBK 控制台防 UnicodeEncodeError）
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

# ==============================================================================
# 一、配置区（用户唯一改动面：改这里做多组合压测）
# ==============================================================================

# 算子服务地址（operator/，须先启动：cd operator && uv run fastapi dev --port 8005）
OPERATOR_BASE_URL = "http://127.0.0.1:8005"
ASSESS_PATH = "/api/v1/operators/assess_situation"
HEALTH_PATH = "/api/v1/health"

# 压测组合：目标数量 × 模型源 × 每组合重复次数
TARGET_COUNTS: list[int] = [2,5,10,20,50,100,150,200]
REPEATS_PER_COMBO = 3

# 超时（秒）：算子为确定性纯函数毫秒级，30s 足够；LLM 对齐生产 120s
OPERATOR_TIMEOUT_SEC = 30.0
LLM_TIMEOUT_SEC = 120.0

# 三 LLM 源（顺序执行；token_plan/deepseek 禁推理对齐生产铁律，bigmodel 例外见下）：
# - token_plan 源：模型 deepseek-v4.1-flash-1214；extra_body enable_thinking=False
# - deepseek 官方源：模型 deepseek-flash；extra_body thinking disabled
# - bigmodel 智谱源：模型 glm-5.3-flash（coding 端点）；extra_body enabled+low。
#   实测（2026-12-21）：该端点对 thinking 参数 200 接受但忽略——disabled/
#   enabled+low/裸调三种 reasoning_tokens 均 ~180、恒出 reasoning_content，
#   即 glm-5.3-flash 在 coding 端点无法禁思考；按「不能禁则最低强度」裁定配
#   enabled+low（参数当前无效但无害，端点日后支持即自动生效为最低档）
# 三源共用同一份确定性目标数据与材料（需求：测试数据保持一样）
MODEL_SOURCES: list[dict] = [
    {
        "name": "token_plan",
        "base_url": "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        "model": "deepseek-v4.1-flash-1214",
        "api_key_env": "TOKEN_PLAN_API_KEY",
        "extra_body": {"enable_thinking": False},
    },
    {
        "name": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
        "api_key_env": "DEEPSEEK_API_KEY",
        "extra_body": {"thinking": {"type": "disabled"}},
    },
    {
        "name": "bigmodel",
        "base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
        "model": "glm-5.3-flash",
        "api_key_env": "BIGMODEL_API_KEY",
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "low"},
    },
]

# 报告文件（追加式：每次运行追加一节，历史数据保留）
REPORT_PATH = Path(__file__).parent / "stress_situation_report.md"

# 轮间隔（秒）：防连续调用触发限流串扰计时
ROUND_INTERVAL_SEC = 1.0

# 算子同组合连续失败阈值（达阈值跳过该组合剩余轮——算子侧持续故障无意义）
OP_CONSECUTIVE_FAIL_LIMIT = 3

# 材料时间戳固定占位（生产为当前时刻；压测固定值保证双源材料字节级一致，
# 时间戳无研判语义）
MATERIAL_TS = "08:00:00"

# ==============================================================================
# 二、scenario 内嵌（借鉴 backend/app/c2/knowledge.py L209-293：km 平面 →
#     经纬度换算三 helper + DEFAULT_SCENARIO 常量原样复刻）
# ==============================================================================

_ORIGIN_LON = 121.62
_ORIGIN_LAT = 31.20
_M_PER_DEG = 111320.0                       # 纬度每度米数
_COS_LAT = math.cos(math.radians(31.20))    # 本纬度圈经度收缩系数


def _km_to_lonlat(x_km: float, y_km: float) -> list[float]:
    """局部平面（x 东 y 北 km）→ [longitude, latitude]（6 位小数）。"""
    lon = _ORIGIN_LON + x_km * 1000.0 / (_M_PER_DEG * _COS_LAT)
    lat = _ORIGIN_LAT + y_km * 1000.0 / _M_PER_DEG
    return [round(lon, 6), round(lat, 6)]


def _circle_vertices(
    center_xy: tuple[float, float], radius_km: float, n: int = 32
) -> list[list[float]]:
    """圆 → n 顶点多边形。"""
    cx, cy = center_xy
    return [
        _km_to_lonlat(cx + radius_km * math.cos(2 * math.pi * i / n),
                      cy + radius_km * math.sin(2 * math.pi * i / n))
        for i in range(n)
    ]


def _band_vertices(baseline_xy: list[list[float]], width_km: float) -> list[list[float]]:
    """带 → 矩形多边形（baseline 两侧各 width/2；仅两点直线基准）。"""
    (x1, y1), (x2, y2) = baseline_xy
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    nx, ny = -dy / length, dx / length
    half = width_km / 2.0
    return [
        _km_to_lonlat(x1 + nx * half, y1 + ny * half),
        _km_to_lonlat(x2 + nx * half, y2 + ny * half),
        _km_to_lonlat(x2 - nx * half, y2 - ny * half),
        _km_to_lonlat(x1 - nx * half, y1 - ny * half),
    ]


# 海防想定（DEFAULT_SCENARIO 原样：南側突防叙事 + 3 要地 + 领海线 + 2 管控区）
SCENARIO: dict = {
    "name": "南海重点管辖海域·无人装备跨域协同想定",
    "enemySide": "south",
    "borderLabel": "领海线",
    "assets": [
        {"name": "值班警戒锚地",
         "assetsCoordinates": _circle_vertices((0.0, 0.0), 1.5, 16),
         "importance": 1.0},
        {"name": "海上油气平台",
         "assetsCoordinates": _circle_vertices((-7.0, 8.0), 1.0, 16),
         "importance": 0.8},
        {"name": "重点管辖航路枢纽",
         "assetsCoordinates": _circle_vertices((9.0, 5.0), 1.2, 16),
         "importance": 0.6},
    ],
    "border": [
        _km_to_lonlat(-20.0, -10.0), _km_to_lonlat(-8.0, -7.0),
        _km_to_lonlat(0.0, -6.0), _km_to_lonlat(8.0, -7.0),
        _km_to_lonlat(20.0, -10.0),
    ],
    "zones": [
        {"name": "领海禁航区", "kind": "alert",
         "zonesCoordinates": _circle_vertices((0.0, 4.0), 9.0)},
        {"name": "海上巡逻警戒带", "kind": "contiguous_zone",
         "zonesCoordinates": _band_vertices([[-22.0, -4.0], [22.0, -4.0]], 4.0)},
    ],
}

# ==============================================================================
# 三、确定性目标工厂（纯函数零随机——三源/多次运行字节级一致）
# ==============================================================================


def _km_offset_to_lonlat(dx_km: float, dy_km: float) -> list[float]:
    """km 偏移 → 经纬度（与 _km_to_lonlat 同一投影，供航迹点换算）。"""
    return _km_to_lonlat(dx_km, dy_km)


def build_targets(n: int) -> list[dict]:
    """生成 n 个敌方目标（TargetSchema 契约：uuid/type/iff/rcs/track，
    extra=forbid 不多塞字段）。

    分布：绕原点（值班警戒锚地）角度 2π·i/n 均匀分布，初始距离
    6+(i%5)*1.5 km；航迹 4 点（t=0/30/60/90 严格升序）沿同一方位向要地
    逐点逼近（半径缩至 55%）；uav/boat 按索引交替，高度/速度按索引公式
    微调保证目标间差异化（触发不同意图/威胁档位，压测面更真实）。
    """
    targets: list[dict] = []
    for i in range(n):
        is_uav = i % 2 == 0
        angle = 2 * math.pi * i / n
        r0 = 6.0 + (i % 5) * 1.5          # 初始距离 km
        bearing = (math.cos(angle), math.sin(angle))  # 单位方位向量（x 东 y 北）
        track = []
        for k, frac in enumerate((1.0, 0.85, 0.70, 0.55)):
            r = r0 * frac
            lon, lat = _km_offset_to_lonlat(bearing[0] * r, bearing[1] * r)
            track.append({
                "t": float(k * 30),
                "longitude": lon,
                "latitude": lat,
                "altitude": float(300 + (i % 5) * 100) if is_uav else 0.0,
                "speed": float(25 + (i % 3)) if is_uav else float(10 + (i % 4)),
            })
        targets.append({
            "uuid": f"stress-{'uav' if is_uav else 'boat'}-{i:03d}",
            "type": "uav" if is_uav else "boat",
            "iff": "hostile",
            "rcs": 1.0,
            "track": track,
        })
    return targets


# ==============================================================================
# 四、输出契约 + system prompt（借鉴 situation_agent/schemas.py 与 prompts.py
#     原文照抄；schema JSON 由自建 AnalysisCardText 生成——prompt 与校验同源）
# ==============================================================================


class AnalysisCardText(BaseModel):
    """本轮研判卡片 AI 产出契约（与生产 AnalysisCardText 字段规范一致）。"""

    headline: str = Field(
        min_length=1,
        max_length=60,
        description="30字内研判卡标题：当轮最主要威胁概括（目标名+威胁等级+关键指数），数字取自矩阵",
    )

    synthesis_text: str = Field(
        min_length=1,
        description=(
            "四段研判文案（段标签开头、换行分隔，总≤200字）："
            "【全局态势】≤70字全域态势综合研判（结合历史趋势），每轮必出；"
            "【轮间变化】≤60字轮间变化（新出现/消失目标、威胁等级跃变、意图转变），无显著变化不写本段"
            "【前兆预警】≤40字演变前兆预警（预计下N拍升级）趋势不明朗不写本段，"
            "【预警抖动】≤30字结论稳定性（结论抖动时提示勿随单轮结论反复调整部署）"
            "——后三段基于对话记忆中历轮研判与当轮态势对比有依据时输出；"
            "记忆中无历史研判（首轮/重启）或无显著变化时不写该段"
        ),
    )


def _analysis_schema_json() -> str:
    """由 AnalysisCardText 生成嵌入 prompt 的输出契约（等价生产 analysis_schema_json）。"""
    return json.dumps(AnalysisCardText.model_json_schema(), ensure_ascii=False)


# 生产 SITUATION_AGENT_SYSTEM_PROMPT 原文（仅 schema 占位换自建等价函数）
SYSTEM_PROMPT = f"""你是边海防指控平台的态势分析智能体（态势分析员），常驻值守，逐轮接收多目标研判矩阵。

职责：结合历史研判记录（你的对话记忆），对当轮态势做全域综合分析，产出本轮研判卡片的标题（headline）与四段结构 AI 研判文案（synthesis_text）。

记忆使用：你的历史消息（checkpoint 恢复的对话记忆）是历轮研判记录——每轮含当轮目标研判矩阵与研判结论 JSON。这些历轮材料是【轮间变化】【前兆预警】【预警抖动】三段的**对比基准**：将当轮矩阵与记忆中最近几轮对比得出轮间变化（新出现/消失目标、威胁等级跃变、意图转变）；据记忆中威胁指数/等级的连续演变趋势做外推预警；据记忆中历轮定级结论判定翻转抖动。记忆里没有的不要臆测。

输出契约（严格 JSON，恰好两个字段，字段规范见下述 schema，无其它任何内容）：
{_analysis_schema_json()}

synthesis_text 四段结构（每段以段标签开头、换行分隔）：
- 【全局态势】每轮必出，≤70字：结合历史态势与当轮矩阵的综合研判
- 【轮间变化】≤60字：对比记忆中最近几轮研判（目标集合/威胁等级/意图/定级），写新出现或消失目标、等级跃变、意图转变；无显著变化不写本段
- 【前兆预警】≤40字：据记忆中威胁指数/等级连续演变趋势外推的升级预警（如"预计≤N拍升级"）；趋势不明朗不写本段
- 【预警抖动】≤30字：记忆中全局等级结论翻转（如 重要→一般→重要 往复）时输出，必须提示"结论抖动，建议维持现有部署，勿随单轮结论反复调整"；无翻转不写本段
- 四段合计≤200字（超长会被系统截断）

铁律：
- 全局威胁等级（低/一般/重要/严重）由态势综合算子确定性输出，你无需输出等级
- headline 与 synthesis_text 中出现的数字（指数/等级/编号）必须取自当轮矩阵，禁止编造
-【轮间变化】【前兆预警】【预警抖动】三段只能基于对话记忆中的历轮研判与当轮矩阵对比得出，记忆中没有的禁止编造；记忆中无历史研判记录时（首轮/记忆清空后）只输出【全局态势】段
- score/level/position 等数据字段由系统确定性生成，禁止编造或修改
- 研判降级的目标（结论不可信）不作为分析重点
- 只输出 JSON 本身，禁止 markdown 围栏、前缀、解释"""

# ==============================================================================
# 五、材料构造（借鉴 situation_agent/agent.py L156-301、L524-542 格式化逻辑；
#     与生产差异：**去掉 _ALERTS/_TARGETS/_MATRIX 三截断上限，全量注入**，
#     时间戳固定占位，matrix 恒空——synthesis 全覆盖，兜底块/降级标注恒无）
# ==============================================================================


def _is_num(v) -> bool:
    """严格数值判定（bool 是 int 子类，显式排除）。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _fmt(v, digits: int = 2) -> str:
    """数值防御格式化：非数/非有限值返 '--'。"""
    if not _is_num(v) or not math.isfinite(v):
        return "--"
    return f"{v:.{digits}f}"


def _m_to_km(v) -> str:
    """米 → km 文本（1 位小数）；非数返 '--'。"""
    if not _is_num(v) or not math.isfinite(v):
        return "--"
    return f"{v / 1000:.1f}km"


def _betp_second(betp: dict) -> str:
    """betp 次优意图段（键 值）；不足两项返空串整段省略。"""
    if not isinstance(betp, dict):
        return ""
    items = [(k, v) for k, v in betp.items() if isinstance(k, str) and k and _is_num(v)]
    if len(items) < 2:
        return ""
    items.sort(key=lambda kv: kv[1], reverse=True)
    return f"次优 {items[1][0]} {_fmt(items[1][1])}"


def _synthesis_global_lines(synthesis: dict) -> list[str]:
    """synthesis 全局增量块行：要地威胁 / 处置优先级 / 分级告警（不截断）。"""
    lines: list[str] = []
    assets = synthesis.get("assetThreats")
    if isinstance(assets, dict) and assets:
        parts = [
            f"{k} {_fmt(v)}"
            for k, v in assets.items()
            if isinstance(k, str) and k and _is_num(v)
        ]
        if parts:
            lines.append("要地威胁：" + "、".join(parts))
    order = synthesis.get("priorityOrder")
    if isinstance(order, list) and order:
        tids = [t for t in order if isinstance(t, str) and t]
        if tids:
            lines.append("处置优先级：" + " > ".join(tids))
    alerts = synthesis.get("alerts")
    if isinstance(alerts, list):
        shown = [a for a in alerts if isinstance(a, str) and a]
        if shown:
            lines.append(f"分级告警（{len(shown)} 条）：")
            lines.extend(f"- {a}" for a in shown)
    return lines


def _target_detail_line(tid: str, s: dict) -> str:
    """单目标 synthesis 全量行：意图 / 威胁 / 运动三段（压测恒非降级）。"""
    intent = s.get("intent") if isinstance(s.get("intent"), dict) else {}
    threat = s.get("threat") if isinstance(s.get("threat"), dict) else {}
    feat = s.get("featuresSummary") if isinstance(s.get("featuresSummary"), dict) else {}
    pa = feat.get("primaryAsset") if isinstance(feat.get("primaryAsset"), dict) else {}

    amb = "（意图待定）" if intent.get("ambiguous") else ""
    second = _betp_second(intent.get("betp"))
    second_part = f" {second}" if second else ""
    intent_part = (
        f"意图 {intent.get('primaryLabel') or '意图待定'}{amb}"
        f"（置信 {_fmt(intent.get('confidence'))}{second_part}）"
    )

    asset_part = (
        f" 首要要地 {threat['primaryAsset']}"
        if isinstance(threat.get("primaryAsset"), str) and threat["primaryAsset"]
        else ""
    )
    factors = threat.get("criteria") if isinstance(threat.get("criteria"), dict) else {}
    factor_txt = "·".join(
        f"{k}{_fmt(v)}"
        for k, v in factors.items()
        if isinstance(k, str) and k and _is_num(v)
    )
    factor_part = f" 因子 {factor_txt}" if factor_txt else ""
    threat_part = (
        f"威胁 {_fmt(threat.get('threatIndex'))}（{threat.get('levelLabel') or '--'}）"
        f"{asset_part}{factor_part}"
    )

    segs: list[str] = []
    if _is_num(feat.get("headingDeg")):
        segs.append(f"航向{feat['headingDeg']:.0f}°")
    if _is_num(feat.get("altitude")):
        segs.append(f"高度{feat['altitude']:.0f}m")
    if _is_num(feat.get("speed")):
        segs.append(f"速度{feat['speed']:.1f}m/s")
    pos = feat.get("position")
    if (
        isinstance(pos, list)
        and len(pos) == 2
        and all(_is_num(x) for x in pos)
    ):
        segs.append(f"位置{pos[0]:.3f},{pos[1]:.3f}")
    if isinstance(feat.get("zone"), str) and feat["zone"]:
        segs.append(f"@{feat['zone']}")
    if isinstance(feat.get("maneuverLabel"), str) and feat["maneuverLabel"]:
        segs.append(feat["maneuverLabel"])
    if feat.get("borderParallel"):
        segs.append("沿基线平行")
    if isinstance(feat.get("bearingFromCenter"), str) and feat["bearingFromCenter"]:
        segs.append(f"方位 {feat['bearingFromCenter']}")

    tail = ""
    if _is_num(pa.get("cpa")):
        tail += f" CPA {_m_to_km(pa['cpa'])}"
    if _is_num(pa.get("tcpa_s")):
        tail += f" TCPA {pa['tcpa_s']:.0f}s"
    if isinstance(pa.get("name"), str) and pa["name"]:
        closing = " 接近中" if pa.get("closing") else ""
        tail += f" 距要地「{pa['name']}」{_m_to_km(pa.get('range'))}{closing}"
    if _is_num(feat.get("borderDistMean")):
        tail += f" 距基线 {_m_to_km(feat['borderDistMean'])}"

    move_part = f" / 运动 {' '.join(segs)}{tail}" if segs or tail else ""
    return (
        f"- {tid}（{s.get('iff') or 'unknown'}）{s.get('typeLabel') or '--'}："
        f"{intent_part} / {threat_part}{move_part}"
    )


def _synthesis_target_lines(synthesis: dict) -> list[str]:
    """synthesis 逐目标详情行（threatIndex 降序，**不截断全量**）。"""
    summaries = synthesis.get("targetSummaries")
    if not isinstance(summaries, list):
        return []
    items = [s for s in summaries if isinstance(s, dict) and s.get("uuid")]
    if not items:
        return []

    def _idx(s: dict) -> float:
        v = s.get("threat") if isinstance(s.get("threat"), dict) else {}
        return v.get("threatIndex") if _is_num(v.get("threatIndex")) else 0.0

    items.sort(key=_idx, reverse=True)
    lines = [f"目标研判详情（{len(items)} 目标）："]
    for s in items:
        lines.append(_target_detail_line(str(s["uuid"]), s))
    return lines


def build_material(synthesis: dict) -> str:
    """user 材料拼装（生产 ainvoke_situation_agent L528-542 范式，去截断）。"""
    parts = [
        f"[当轮研判 {MATERIAL_TS}]",
        (
            f"态势算子：全局威胁等级「{synthesis.get('globalLevelLabel', '低')}」，"
            f"{synthesis.get('mainAttackText', '')}"
        ),
    ]
    parts.extend(_synthesis_global_lines(synthesis))
    parts.extend(_synthesis_target_lines(synthesis))
    parts.append("请结合历史推送态势输出本轮标题与四段结构分析 JSON。")
    return "\n".join(p for p in parts if p)


# ==============================================================================
# 六、解析层（借鉴 _parse_card_text L368-393 四步链：剥围栏→loads→正则回退→
#     model_validate；解析在 LLM 停表之后做，不占耗时口径）
# ==============================================================================


def parse_card_text(text: str) -> AnalysisCardText | None:
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    obj = None
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        m2 = re.search(r"\{.*\}", s, re.DOTALL)
        if m2:
            try:
                obj = json.loads(m2.group(0))
            except json.JSONDecodeError:
                obj = None
    if not isinstance(obj, dict):
        return None
    try:
        return AnalysisCardText.model_validate(obj)
    except ValidationError:
        return None


# ==============================================================================
# 七、算子调用层（统一错误体 {"error":{code,message,operator}}）
# ==============================================================================


class OperatorFailure(Exception):
    """算子调用失败（不可达/4xx/5xx/坏响应）——status_code 与可诊断文案。"""

    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind = kind      # OP_UNREACH / OP_4XX / OP_5XX
        self.detail = detail


async def call_operator(client: httpx.AsyncClient, targets: list[dict]) -> dict:
    """POST assess_situation（intentResults/threatResults 不传——算子内部自算）。

    非 2xx / 不可达 / 关键字段缺失 → OperatorFailure。
    """
    body = {"targets": targets, "scenario": SCENARIO}
    try:
        resp = await client.post(ASSESS_PATH, json=body)
    except httpx.ConnectError as e:
        raise OperatorFailure("OP_UNREACH", f"算子不可达：{e}") from e
    except httpx.TimeoutException as e:
        raise OperatorFailure("OP_5XX", f"算子超时：{type(e).__name__}") from e
    except httpx.HTTPError as e:
        raise OperatorFailure("OP_UNREACH", f"算子网络异常：{type(e).__name__}: {e}") from e
    if resp.status_code >= 400:
        try:
            err = (resp.json() or {}).get("error") or {}
            detail = f"HTTP {resp.status_code} code={err.get('code')} msg={err.get('message')}"
        except ValueError:
            detail = f"HTTP {resp.status_code} body={resp.text[:120]}"
        kind = "OP_4XX" if resp.status_code < 500 else "OP_5XX"
        raise OperatorFailure(kind, detail)
    try:
        output = resp.json()
    except ValueError as e:
        raise OperatorFailure("OP_5XX", f"响应非 JSON：{resp.text[:120]}") from e
    if not isinstance(output, dict) or "globalThreatLevel" not in output \
            or not isinstance(output.get("targetSummaries"), list):
        raise OperatorFailure("OP_5XX", "响应缺少 globalThreatLevel/targetSummaries 关键字段")
    return output


# ==============================================================================
# 八、LLM 层（create_agent 智能体三源 + checkpoint 跨轮记忆，借鉴
#     situation_agent：tools=[] + system_prompt 静态注入不进 checkpoint；
#     temperature=0.0 对齐生产，max_retries=0 保真实耗时）
# ==============================================================================


def build_llm(src: dict, api_key: str) -> ChatOpenAI:
    return ChatOpenAI(
        base_url=src["base_url"],
        api_key=api_key,
        model=src["model"],
        temperature=0.0,
        timeout=LLM_TIMEOUT_SEC,
        max_retries=0,
        extra_body=src["extra_body"],
    )


def build_agent(src: dict, api_key: str, saver: InMemorySaver):
    """create_agent 智能体（借鉴 situation_agent 构建方式）。

    checkpointer 用进程内 InMemorySaver 替代生产 Redis saver：脚本自包含
    不依赖 Redis，进程退出记忆即散（跨运行零残留）。生产 4 中间件不搬
    （app.* 禁 import）：tools=[] 无工具循环、max_retries=0 本就不重试、
    单轮 1 次 model call 不可达调用上限——纯文本快路径零影响。
    """
    return create_agent(
        model=build_llm(src, api_key),
        tools=[],
        checkpointer=saver,
        name=f"stress_{src['name']}",
        system_prompt=SYSTEM_PROMPT,
    )


def _last_ai_text(result: dict) -> str:
    """agent.ainvoke 返回 → 末条消息文本（借鉴 _shared.last_ai_text 自写）。"""
    content = result["messages"][-1].content
    return content if isinstance(content, str) else str(content)


# ==============================================================================
# 九、上下文超限检测（异常链逐层小写匹配关键词；超限确定性 → 整组跳过）
# ==============================================================================

CONTEXT_OVERFLOW_MARKERS = [
    "maximum context length", "context length exceeded", "context_length_exceeded",
    "too long", "too many tokens", "exceeds the model", "exceeds the context",
    "input too large", "prompt is too long", "maximum_prompt_tokens",
    "reduce the length", "超过上下文", "输入过长", "上下文长度",
]


def is_context_overflow(exc: BaseException) -> bool:
    """沿 __cause__/__context__ 因果链逐层匹配（LangChain 会包一层 openai 异常）。"""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        text = f"{type(cur).__name__}: {cur}".lower()
        if any(marker in text for marker in CONTEXT_OVERFLOW_MARKERS):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


# ==============================================================================
# 十、主流程（预检 → 三层循环 → 逐轮即时落报告 → 统计汇总）
# ==============================================================================

# 状态短码（异常分类矩阵）
ST_OK = "OK"
ST_PARSE_FAIL = "PARSE_FAIL"
ST_LLM_TIMEOUT = "LLM_TIMEOUT"
ST_CTX_OVERFLOW = "CTX_OVERFLOW"
ST_SUSPECT_OVERFLOW = "SUSPECT_OVERFLOW"
ST_LLM_AUTH = "LLM_AUTH"
ST_LLM_ERROR = "LLM_ERROR"
ST_OP_UNREACH = "OP_UNREACH"
ST_OP_4XX = "OP_4XX"
ST_OP_5XX = "OP_5XX"


def _md_escape(text: str) -> str:
    """md 表格单元格转义（管道符与换行）。"""
    return (text or "").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _fmt_sec(v: float | None) -> str:
    return f"{v:.3f}" if isinstance(v, (int, float)) else "-"


def _append_report(text: str) -> None:
    """追加写报告（UTF-8；每轮即时落盘，崩溃保住已完成数据）。"""
    with REPORT_PATH.open("a", encoding="utf-8") as f:
        f.write(text)


def _report_row(row: dict) -> str:
    note = row.get("note") or ""
    if not note and row["status"] == ST_OK:
        note = (row.get("headline") or "")[:20]
    table = (
        f"| {row['n_targets']} | {row['source']} | {row['repeat']} "
        f"| {_fmt_sec(row.get('llm_sec'))} "
        f"| {row.get('material_chars') or '-'} | {row.get('prompt_tokens') or '-'} "
        f"| {row.get('output_chars') or '-'} | {row['status']} | {_md_escape(note)} |\n"
    )
    # 折叠块：本轮实际收发的消息全文（复现三要素 system+user+output，system 见节头）。
    # 围栏用四反引号——AI 原文常含 ```json 围栏（PARSE_FAIL 排障关键），三反引号会被提前闭合
    details = [
        f"<details><summary>n={row['n_targets']} src={row['source']} r={row['repeat']}"
        f" · 材料 {row.get('material_chars') or '-'} 字 · 输出 {row.get('output_chars') or '-'} 字"
        f"</summary>\n",
    ]
    material = row.get("material")
    details.append("\n**user 消息（材料）**\n\n````text\n"
                   + (material if material else "（本轮未构造——算子段失败）")
                   + "\n````\n")
    if "ai_raw" in row:
        # 记解析前原文（异常轮无 resp：超时/401/LLM_ERROR/超限，不设该键）
        details.append("\n**AI 原始输出（解析前）**\n\n````json\n"
                       + row["ai_raw"] + "\n````\n")
    details.append("\n</details>\n")
    return table + "".join(details)


def _stats_block(rows: list[dict]) -> str:
    """统计表（按 目标数×源 分组，仅 OK 轮；均值/min/max 三组）。"""

    def _agg(vals: list[float]) -> str:
        if not vals:
            return "-"
        return f"{sum(vals) / len(vals):.3f}/{min(vals):.3f}/{max(vals):.3f}"

    lines = [
        "\n## 统计（仅 OK 轮；avg/min/max）\n",
        "| 目标数 | 源 | 成功数 | LLM avg/min/max (s) |",
        "|---|---|---|---|",
    ]
    keys: list[tuple[int, str]] = []
    for r in rows:
        key = (r["n_targets"], r["source"])
        if key not in keys:
            keys.append(key)
    for n, src in keys:
        ok = [r for r in rows
              if r["n_targets"] == n and r["source"] == src and r["status"] == ST_OK]
        llm = [r["llm_sec"] for r in ok if isinstance(r.get("llm_sec"), float)]
        lines.append(f"| {n} | {src} | {len(ok)} | {_agg(llm)} |")
    return "\n".join(lines) + "\n"


def _load_api_keys() -> dict[str, str]:
    """dotenv 加载 backend/.env 后取各源 key（真实 env 优先；缺失中文报错退出）。"""
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
    import os

    keys: dict[str, str] = {}
    missing: list[str] = []
    for src in MODEL_SOURCES:
        val = os.getenv(src["api_key_env"], "").strip()
        if not val:
            missing.append(src["api_key_env"])
        keys[src["name"]] = val
    if missing:
        print(f"[FATAL] 缺少 LLM API key：{('、'.join(missing))}——请检查 backend/.env 后重跑")
        sys.exit(1)
    return keys


async def _preflight(client: httpx.AsyncClient) -> bool:
    """算子探活（GET /api/v1/health）；不可达直接退出（压测无意义）。"""
    try:
        resp = await client.get(HEALTH_PATH)
        if resp.status_code < 400:
            print(f"[预检] 算子在线：{OPERATOR_BASE_URL}{HEALTH_PATH}")
            return True
        print(f"[FATAL] 算子探活异常 HTTP {resp.status_code}——请检查算子服务后重跑")
        return False
    except httpx.HTTPError as e:
        print(f"[FATAL] 算子不可达：{OPERATOR_BASE_URL}（{type(e).__name__}: {e}）\n"
              f"        请先启动：cd operator && uv run fastapi dev --port 8005")
        return False


async def run_round(
    http: httpx.AsyncClient,
    agent,
    thread_id: str,
    src_name: str,
    n_targets: int,
    repeat: int,
) -> dict:
    """单轮：目标构造 → 算子（不计时）→ 材料构造（不计时）→ LLM（计时）→
    解析（停表后）。同组合多轮共 thread——checkpoint 记忆跨轮累积（借鉴
    situation_agent：r1 首轮无记忆，r2+ 凭历轮 (材料, 结论) 对产出轮间
    变化/前兆预警）。返回行记录；异常按分类矩阵落状态，不向上抛。"""
    row: dict = {"n_targets": n_targets, "source": src_name, "repeat": repeat,
                 "status": ST_OK, "note": ""}
    targets = build_targets(n_targets)  # 计时窗口外

    # ---- 算子段（毫秒级纯函数，不计时） ----
    try:
        synthesis = await call_operator(http, targets)
    except OperatorFailure as e:
        row["status"] = {"OP_UNREACH": ST_OP_UNREACH, "OP_4XX": ST_OP_4XX,
                         "OP_5XX": ST_OP_5XX}[e.kind]
        row["note"] = e.detail[:160]
        return row

    # ---- 材料构造（计时窗口外；不截断全量注入） ----
    material = build_material(synthesis)
    row["material_chars"] = len(material)
    row["material"] = material  # 报告折叠块全文记录（用户消息）

    # ---- 计时：LLM 段（ainvoke 发起 → 输出完成；记忆注入/checkpoint 读写
    #      含在内——对齐生产 situation_agent 耗时语义） ----
    t1 = time.perf_counter()
    try:
        resp = await agent.ainvoke(
            {"messages": [HumanMessage(content=material)]},
            config={"configurable": {"thread_id": thread_id}, "recursion_limit": 8},
        )
    except openai.AuthenticationError as e:
        row["status"] = ST_LLM_AUTH
        row["note"] = f"401 认证失败：{str(e)[:120]}"
        return row
    except (openai.APITimeoutError, asyncio.TimeoutError) as e:
        row["status"] = ST_LLM_TIMEOUT
        row["note"] = f"超时 >{LLM_TIMEOUT_SEC}s"
        return row
    except openai.BadRequestError as e:
        # 400：上下文超限（关键词命中）或未识别错误（疑似超限，保守同处理）
        if is_context_overflow(e):
            row["status"] = ST_CTX_OVERFLOW
            row["note"] = f"上下文超限：{str(e)[:160]}"
        else:
            row["status"] = ST_SUSPECT_OVERFLOW
            row["note"] = f"疑似超限（400 未识别）：{str(e)[:160]}"
        return row
    except Exception as e:  # noqa: BLE001 —— 其余 LLM 异常记类名继续
        row["status"] = ST_LLM_ERROR
        row["note"] = f"{type(e).__name__}: {str(e)[:120]}"
        return row
    row["llm_sec"] = time.perf_counter() - t1

    raw = _last_ai_text(resp)
    row["output_chars"] = len(raw)
    row["ai_raw"] = raw  # 报告折叠块全文记录（解析前 AI 原文）
    # prompt_tokens 观测（超限分析用）：末条 AIMessage 的 usage_metadata
    # 缺席时回退 response_metadata.token_usage（各网关/版本回填位置不一）
    last_msg = resp["messages"][-1]
    usage = getattr(last_msg, "usage_metadata", None)
    if not (isinstance(usage, dict) and usage.get("prompt_tokens")):
        meta = getattr(last_msg, "response_metadata", None) or {}
        usage = meta.get("token_usage") if isinstance(meta, dict) else None
    if isinstance(usage, dict) and usage.get("prompt_tokens"):
        row["prompt_tokens"] = usage["prompt_tokens"]

    # ---- 解析（LLM 停表之后；失败不影响耗时数据） ----
    card = parse_card_text(raw)
    if card is None:
        row["status"] = ST_PARSE_FAIL
        row["note"] = f"原文前 80 字：{raw[:80]}"
    else:
        row["headline"] = card.headline
    return row


def _print_row(row: dict) -> None:
    head = f" headline={row['headline'][:24]}" if row.get("headline") else ""
    note = f" {row['note']}" if row.get("note") else ""
    print(f"[n={row['n_targets']:>3} src={row['source']:<10} r={row['repeat']}] "
          f"llm={_fmt_sec(row.get('llm_sec'))}s "
          f"{row['status']}{head}{note}")


async def main() -> int:
    api_keys = _load_api_keys()
    rows: list[dict] = []

    async with httpx.AsyncClient(
        base_url=OPERATOR_BASE_URL, timeout=OPERATOR_TIMEOUT_SEC
    ) as http:
        if not await _preflight(http):
            return 1

        # 报告节头（本次运行的组合与口径说明；明细行逐轮追加）
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        saver = InMemorySaver()
        src_desc = "、".join(f"{s['name']}({s['model']})" for s in MODEL_SOURCES)
        _append_report(
            f"\n---\n\n# 态势链路压测 · 运行 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"- 算子：`{OPERATOR_BASE_URL}{ASSESS_PATH}`（assess_situation 态势装配算子）\n"
            f"- 模型源：{src_desc}\n"
            f"- 目标数量：{TARGET_COUNTS}；每组合重复：{REPEATS_PER_COMBO}\n"
            f"- 记忆：create_agent 智能体 + InMemorySaver checkpoint（进程内）——每源每"
            f"组合独立 thread `stress-{run_id}-{{源}}-n{{目标数}}`，运行内跨轮累积"
            f"（r1 首轮无记忆，r2+ 凭记忆产出轮间变化/前兆预警）、运行间零残留\n"
            f"- 耗时口径：总耗时 = LLM 段（ainvoke 发起→输出完成）单独计时（含记忆注入"
            f"与 checkpoint 读写）；算子/目标构造/材料构造/结果解析不计入\n\n"
            f"## 明细\n\n"
            f"<details><summary>SYSTEM_PROMPT（固定，复现三要素 system+user+output）</summary>\n"
            f"\n````text\n{SYSTEM_PROMPT}\n````\n\n</details>\n"
            f"| 目标数 | 源 | 轮 | LLMs | 材料字 | prompt_tok | 输出字 | 状态 | 备注 |\n"
            f"|---|---|---|---|---|---|---|---|---|\n"
        )

        try:
            for n in TARGET_COUNTS:
                for src in MODEL_SOURCES:
                    agent = build_agent(src, api_keys[src["name"]], saver)
                    thread_id = f"stress-{run_id}-{src['name']}-n{n}"
                    op_fail_streak = 0
                    skip_rest = False
                    for r in range(1, REPEATS_PER_COMBO + 1):
                        if skip_rest:
                            break
                        row = await run_round(http, agent, thread_id, src["name"], n, r)
                        rows.append(row)
                        _append_report(_report_row(row))
                        _print_row(row)

                        # 上下文超限（含疑似）确定性 → 跳过该源该组合剩余轮
                        if row["status"] in (ST_CTX_OVERFLOW, ST_SUSPECT_OVERFLOW):
                            remain = REPEATS_PER_COMBO - r
                            print(f"[SKIP] targets={n} src={src['name']} "
                                  f"上下文超限/疑似超限，跳过该组合剩余 {remain} 轮"
                                  f"（材料字 {row.get('material_chars') or '-'}）")
                            skip_rest = True
                        # 401（key 错）→ 中止该源剩余全部
                        elif row["status"] == ST_LLM_AUTH:
                            print(f"[ABORT] 源 {src['name']} 认证失败，"
                                  f"中止该源剩余全部组合——请检查 {src['api_key_env']}")
                            break
                        # 算子连续故障 → 跳过该组合剩余轮
                        elif row["status"] in (ST_OP_UNREACH, ST_OP_4XX, ST_OP_5XX):
                            op_fail_streak += 1
                            if op_fail_streak >= OP_CONSECUTIVE_FAIL_LIMIT:
                                print(f"[SKIP] targets={n} src={src['name']} "
                                      f"算子连续失败 {op_fail_streak} 轮，跳过该组合剩余轮")
                                skip_rest = True
                        else:
                            op_fail_streak = 0

                        if r < REPEATS_PER_COMBO and not skip_rest:
                            await asyncio.sleep(ROUND_INTERVAL_SEC)
        except KeyboardInterrupt:
            print("\n[中断] 用户中断——已完成轮次照常出统计")
        finally:
            _append_report(_stats_block(rows))
            print(f"\n[完成] 共 {len(rows)} 轮；报告已追加：{REPORT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
