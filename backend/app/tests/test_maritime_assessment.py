"""refresh_maritime_assessment（app/agent/tool/maritime.py，consult 实例内部
工具）单测：三算子并行 / 单目标降级 / 综合 fallback / 空窗口 / 意图失败仍跑
threat。

纯内存单测（算子 mock 在 tool.maritime 模块命名空间，registry 用真单例 +
当前时刻 seed；fallback_synthesis / build_matrix 真实执行——纯规则）。
pytestmark no_db_reset 跳过 conftest 全表 TRUNCATE。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.agent.tool import maritime as asmt
from app.agent.tool._shared.exceptions import OperatorError

pytestmark = pytest.mark.no_db_reset


async def _seed_registry(n=3):
    from app.agent.tracks.schemas import UpstreamTargetIncrement
    from app.agent.tracks.window import track_registry
    await track_registry.clear()
    # ts 取当前时刻——写死历史时间跨天后会被 TTL 窗口清掉（踩过的坑）
    now = int(time.time())
    pts = []
    for i in range(n):
        # 每目标 2 点（<2 点 schema_from_points 返 None 被跳过）
        for dt in (-1, 0):
            pts.append(UpstreamTargetIncrement(
                uuid=f"T-{i}", t=now + dt,
                type="uav" if i == 1 else "boat",
                iff="hostile" if i == 0 else "unknown",
                rcs=0.4,
                longitude=121.63 + i * 0.001, latitude=31.21,
                altitude=0.0, speed=20.0,
                domain="air" if i == 1 else "surface",
            ))
    await track_registry.append_batch(pts)
    return track_registry


def _install_operator_mocks(monkeypatch, fail_intent=(), fail_threat=(), delay=0.05):
    """mock 三算子（assessment 命名空间）；返回观测记录。

    fail_intent / fail_threat 分开传——意图失败目标必须照跑 threat（语义守护）。
    threat_index 按目标编号递增（T-0=0.40 … T-2=0.60），便于断言矩阵倒序与
    fallback_synthesis 的 top。
    """
    obs = {"concurrent": 0, "peak": 0, "threat_intents": []}

    async def fake_af_intent(schema, scenario):
        tid = schema["uuid"]
        obs["concurrent"] += 1
        obs["peak"] = max(obs["peak"], obs["concurrent"])
        await asyncio.sleep(delay)
        obs["concurrent"] -= 1
        if tid in fail_intent:
            raise OperatorError(f"{tid} 意图算子不可达")
        return {
            "uuid": tid,
            "intent": {"primaryIntent": "benign", "primaryLabel": "正常过境",
                       "confidence": 0.9, "ambiguous": False},
            "featuresSummary": {
                "position": [121.63, 31.21], "speed": 20.0, "headingDeg": 300.0,
                "zone": "远域（预警区外）", "maneuverLabel": "常规航行",
                "primaryAsset": {"name": "指挥中心", "cpa": 6000.0, "tcpa": 600.0},
                "domain": "surface",
            },
        }

    async def fake_af_threat(schema, scenario, intent_result=None):
        tid = schema["uuid"]
        obs["concurrent"] += 1
        obs["peak"] = max(obs["peak"], obs["concurrent"])
        await asyncio.sleep(delay)
        obs["concurrent"] -= 1
        obs["threat_intents"].append((tid, intent_result))
        if tid in fail_threat:
            raise OperatorError(f"{tid} 威胁算子不可达")
        index = 0.40 + int(tid.split("-")[1]) * 0.10
        level = {0.40: ("low", "低"), 0.50: ("moderate", "一般"), 0.60: ("high", "重要")}.get(
            round(index, 2), ("low", "低")
        )
        return {
            "uuid": tid,
            "threat": {"threatIndex": index, "threatLevel": level[0],
                       "levelLabel": level[1], "primaryAsset": "指挥中心"},
            "intent": {"primaryIntent": "benign", "primaryLabel": "正常过境",
                       "confidence": 0.9, "ambiguous": False},
            "featuresSummary": {
                "position": [121.63, 31.21], "speed": 20.0, "headingDeg": 300.0,
                "zone": "远域（预警区外）", "maneuverLabel": "常规航行",
                "primaryAsset": {"name": "指挥中心", "cpa": 6000.0, "tcpa": 600.0},
                "domain": "surface",
            },
        }

    async def fake_af_situation(schemas, scenario, intents=None, threats=None):
        return {
            "globalThreatLevel": "low", "globalLevelLabel": "低",
            "mainAttackText": "测试简报", "mainAttackBearing": 90.0,
            "assetThreats": {},
            "priorityOrder": [s["uuid"] for s in schemas],
            "alerts": [],
            "targetSummaries": [],
        }

    monkeypatch.setattr(asmt, "af_assess_intent", fake_af_intent)
    monkeypatch.setattr(asmt, "af_evaluate_threat", fake_af_threat)
    monkeypatch.setattr(asmt, "af_assess_situation", fake_af_situation)
    return obs


class TestRefreshAssessment:
    async def test_normal_snapshot_with_parallelism(self, monkeypatch):
        reg = await _seed_registry(n=3)
        obs = _install_operator_mocks(monkeypatch)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        # 综合 + 矩阵行齐全
        assert "全域威胁等级「低」" in out and "测试简报" in out
        assert "处置顺序：T-0 > T-1 > T-2" in out  # mock synthesis 按输入序回显
        for tid in ("T-0", "T-1", "T-2"):
            assert tid in out and "正常过境" in out
        # 矩阵行按 threat_index 倒序（T-2=0.60 首行）
        matrix_lines = [ln for ln in out.splitlines() if ln.startswith("- T-")]
        assert matrix_lines[0].startswith("- T-2")
        assert "威胁指数 0.60（重要）" in matrix_lines[0]
        # 三目标全部 threat 拿到完整意图（无丢失；传的是 IntentResult 子 dict）
        assert len(obs["threat_intents"]) == 3
        assert all(
            (ir or {}).get("primaryLabel") == "正常过境"
            for _, ir in obs["threat_intents"]
        )
        # 并行发生（3 目标 × 50ms 串行 >300ms，并行应观测到并发峰值 ≥2）
        assert obs["peak"] >= 2, "intent/threat 应并行执行"
        await reg.clear()

    async def test_single_target_degradation(self, monkeypatch):
        reg = await _seed_registry(n=3)
        _install_operator_mocks(monkeypatch, fail_intent={"T-1"}, fail_threat={"T-1"})
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        lines = out.splitlines()
        t1 = next(ln for ln in lines if ln.startswith("- T-1"))
        assert "研判降级" in t1  # 失败目标标注
        for tid in ("T-0", "T-2"):
            ln = next(l for l in lines if l.startswith(f"- {tid}"))
            assert "研判降级" not in ln  # 其余不受牵连
        # 降级目标意图回退「意图待定」仍进矩阵（置信 0.00）
        assert "意图待定" in t1 and "置信 0.00" in t1
        await reg.clear()

    async def test_synthesis_fallback(self, monkeypatch):
        reg = await _seed_registry(n=3)
        _install_operator_mocks(monkeypatch)

        async def boom(schemas, scenario, intents=None, threats=None):
            raise OperatorError("综合算子不可达")

        monkeypatch.setattr(asmt, "af_assess_situation", boom)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        # fallback_synthesis 真实执行：top=T-2(0.60 high) → 全域「重要」
        assert "全域威胁等级「重要」" in out
        assert "全域研判降级（规则估算）：威胁最高 T-2" in out
        assert "处置顺序：T-2 > T-1 > T-0" in out  # 威胁降序
        await reg.clear()

    async def test_empty_window(self, monkeypatch):
        from app.agent.tracks.window import track_registry
        await track_registry.clear()
        _install_operator_mocks(monkeypatch)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        assert "时间窗内无航迹数据" in out

    async def test_intent_failure_still_runs_threat(self, monkeypatch):
        """意图失败的目标照跑 threat（透传 None 由算子内部自算），不阻断其余目标。"""
        reg = await _seed_registry(n=3)
        obs = _install_operator_mocks(monkeypatch, fail_intent={"T-1"})
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        # T-1 的 threat 收到 None（降级透传），且三个目标 threat 全跑
        intents = dict(obs["threat_intents"])
        assert intents["T-1"] is None
        assert intents["T-0"] is not None and intents["T-2"] is not None
        assert "T-1" in out  # 矩阵仍含该目标（意图降级，威胁正常）
        await reg.clear()

    async def test_tool_never_raises(self, monkeypatch):
        """@tool 铁律：整体异常降级为 ⚠️ 文案，不抛。"""
        reg = await _seed_registry(n=1)

        async def boom(*a, **kw):
            raise RuntimeError("registry 挂了")

        monkeypatch.setattr(asmt, "af_assess_intent", boom)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        assert out.startswith("⚠️")
        await reg.clear()
