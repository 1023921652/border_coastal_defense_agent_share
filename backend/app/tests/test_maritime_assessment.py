"""refresh_maritime_assessment（app/agent/tool/maritime.py，consult 实例内部
工具）单测：三算子并行 / 单目标降级 / 综合 fallback / 空窗口 / 意图失败仍跑
threat。

纯内存单测（算子 mock 在 tool.maritime 模块命名空间，registry 用真单例 +
当前时刻 seed；fallback_synthesis / build_card_targets 真实执行——纯规则）。
pytestmark no_db_reset 跳过 conftest 全表 TRUNCATE。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.agent.tool import maritime as asmt
from app.agent.tool._shared.exceptions import OperatorError

pytestmark = pytest.mark.no_db_reset


async def _seed_registry(n=3):
    from app.agent.tracks.schemas import TrackPoint
    from app.agent.tracks.window import track_registry
    await track_registry.clear()
    # ts 取当前时刻——写死历史日期跨天后会被 TTL 窗口清掉（踩过的坑）
    now_iso = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    pts = [
        TrackPoint(
            target_id=f"T-{i}", lon=121.5 + i * 0.01, lat=31.2,
            sog=5.0 + i, cog=90.0, ts=now_iso,
            flag="black" if i == 0 else "unknown", anomaly_tags=[],
        )
        for i in range(n)
    ]
    await track_registry.append_batch(pts)
    return track_registry


def _install_operator_mocks(monkeypatch, fail_intent=(), fail_threat=(), delay=0.05):
    """mock 三算子（assessment 命名空间）；返回观测记录。

    fail_intent / fail_threat 分开传——意图失败目标必须照跑 threat（语义守护）。
    threat_score 按目标递增，便于断言 fallback_synthesis 的 top 与排序。
    """
    obs = {"concurrent": 0, "peak": 0, "threat_intents": []}

    async def fake_af_intent(target_id, track_window, context_hint=""):
        obs["concurrent"] += 1
        obs["peak"] = max(obs["peak"], obs["concurrent"])
        await asyncio.sleep(delay)
        obs["concurrent"] -= 1
        if target_id in fail_intent:
            raise OperatorError(f"{target_id} 意图算子不可达")
        return {"intent": "正常过境", "confidence": 0.9, "triggers": [], "reason": "测试"}

    async def fake_af_threat(target_id, track_window, intent_result, zone_relation=""):
        obs["concurrent"] += 1
        obs["peak"] = max(obs["peak"], obs["concurrent"])
        await asyncio.sleep(delay)
        obs["concurrent"] -= 1
        obs["threat_intents"].append((target_id, intent_result.get("intent")))
        if target_id in fail_threat:
            raise OperatorError(f"{target_id} 威胁算子不可达")
        score = 40 + int(target_id.split("-")[1]) * 10
        return {"threat_score": score, "threat_level": "medium", "factors": [], "reason": "测试"}

    async def fake_af_synthesis(targets):
        return {"global_index": 30, "summary": "测试简报",
                "focus_order": [t["target_id"] for t in targets]}

    monkeypatch.setattr(asmt, "af_intent", fake_af_intent)
    monkeypatch.setattr(asmt, "af_threat", fake_af_threat)
    monkeypatch.setattr(asmt, "af_synthesis", fake_af_synthesis)
    return obs


class TestRefreshAssessment:
    async def test_normal_snapshot_with_parallelism(self, monkeypatch):
        reg = await _seed_registry(n=3)
        obs = _install_operator_mocks(monkeypatch)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        # 综合 + 矩阵行齐全
        assert "全域态势指数 30/100" in out and "测试简报" in out
        assert "关注顺序：T-0 > T-1 > T-2" in out  # mock synthesis 按输入序回显
        for tid in ("T-0", "T-1", "T-2"):
            assert tid in out and "正常过境" in out
        # 矩阵行按 threat_score 倒序（T-2=60 首行）
        assert out.splitlines()[-3].startswith("- T-2")
        # 三目标全部 threat 拿到完整意图（无丢失）
        assert len(obs["threat_intents"]) == 3
        assert all(intent == "正常过境" for _, intent in obs["threat_intents"])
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
        # 降级目标 intent=未知 仍进矩阵（confidence 0.00）
        assert "未知" in t1
        await reg.clear()

    async def test_synthesis_fallback(self, monkeypatch):
        reg = await _seed_registry(n=3)
        _install_operator_mocks(monkeypatch)

        async def boom(targets):
            raise OperatorError("综合算子不可达")

        monkeypatch.setattr(asmt, "af_synthesis", boom)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        # fallback_synthesis 真实执行：top=T-2(60) → index=30，高危 0 个
        assert "全域态势指数 30/100" in out
        assert "T-2 威胁 60 分（medium），高危目标 0 个" in out
        await reg.clear()

    async def test_empty_window(self, monkeypatch):
        from app.agent.tracks.window import track_registry
        await track_registry.clear()
        _install_operator_mocks(monkeypatch)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        assert "时间窗内无航迹数据" in out

    async def test_intent_failure_still_runs_threat(self, monkeypatch):
        """意图失败的目标照跑 threat（拿降级 intent_result），不阻断其余目标。"""
        reg = await _seed_registry(n=3)
        obs = _install_operator_mocks(monkeypatch, fail_intent={"T-1"})
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        # T-1 的 threat 收到降级意图结果（"未知"），且三个目标 threat 全跑
        intents = dict(obs["threat_intents"])
        assert intents["T-1"] == "未知"
        assert intents["T-0"] == "正常过境" and intents["T-2"] == "正常过境"
        assert "T-1" in out  # 矩阵仍含该目标（意图降级，威胁正常）
        await reg.clear()

    async def test_tool_never_raises(self, monkeypatch):
        """@tool 铁律：整体异常降级为 ⚠️ 文案，不抛。"""
        reg = await _seed_registry(n=1)

        async def boom(*a, **kw):
            raise RuntimeError("registry 挂了")

        monkeypatch.setattr(asmt, "af_intent", boom)
        out = await asmt.refresh_maritime_assessment.ainvoke({})
        assert out.startswith("⚠️")
        await reg.clear()
