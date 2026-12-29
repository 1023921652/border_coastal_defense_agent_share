"""route_to_situation_agent（situation_agent/tools.py，主控全局综合态势
研判路由工具）单测：正常路径 / 空窗提示 / 算子 OperatorError 降级仍跑 LLM
（镜像 _direct_round 不弃轮）/ ainvoke 返 None 确定性降级 / 未知异常 ⚠️ /
TenantContextMissingError 穿透 / epilogue=False 回写去重守护（用户裁定
锁定：工具结果已在 supervisor-consult 会话，跳过收尾回写防同会话重复注入）。

纯内存单测：af_assess_situation 打 tools 模块命名空间（顶层 from-import）；
ainvoke_situation_agent 打 agent 定义模块（tools 函数体内延迟 import）；
assembly 纯函数走真实现。registry 真单例 + 当前时刻 seed（防跨天 TTL）。
scenario 走 conftest _isolate_c2 预填缓存（零真网）。
pytestmark no_db_reset 跳过 conftest 全表 TRUNCATE。
"""
from __future__ import annotations

import time

import pytest

from app.agent.subagent.situation_agent import agent as sit_agent
from app.agent.subagent.situation_agent import tools as sit_tools
from app.agent.tool._shared.exceptions import (
    OperatorError,
    TenantContextMissingError,
)

pytestmark = pytest.mark.no_db_reset


async def _seed_two_targets():
    """窗口塞两敌性目标各 2 点（当前时刻——写死历史时间跨天被 TTL 清掉的坑）。"""
    from app.agent.tracks.schemas import UpstreamTargetIncrement
    from app.agent.tracks.window import track_registry
    await track_registry.clear()
    now = int(time.time())
    pts = []
    for uuid, lon in (("T-17", 121.63), ("T-21", 121.70)):
        pts.extend(
            UpstreamTargetIncrement(
                uuid=uuid, t=now + dt, type="uav", iff="unknown", rcs=0.4,
                longitude=lon, latitude=31.21,
                altitude=100.0, speed=30.0, domain="air",
            )
            for dt in (-1, 0)
        )
    await track_registry.append_batch(pts)
    return track_registry


def _synthesis_payload() -> dict:
    def _one(uuid: str) -> dict:
        return {
            "uuid": uuid, "iff": "unknown", "type": "uav", "typeLabel": "无人机",
            "intent": {"primaryIntent": "recon", "primaryLabel": "观察侦察",
                       "confidence": 0.86, "ambiguous": False},
            "threat": {"threatIndex": 0.72, "threatLevel": "high",
                       "levelLabel": "重要", "primaryAsset": "指挥中心"},
            "featuresSummary": {
                "zone": "警戒带", "maneuverLabel": "盘旋机动", "domain": "air",
                "primaryAsset": {"name": "指挥中心", "cpa": 5200.0, "tcpa": 420.0},
            },
        }

    return {
        "globalThreatLevel": "high", "globalLevelLabel": "高",
        "mainAttackText": "主攻方向：东侧警戒带",
        "targetSummaries": [_one("T-17"), _one("T-21")],
    }


def _install_mocks(monkeypatch, *, situation=None, ainvoke_result="unset"):
    """mock 综合算子（tools 命名空间）与态势智能体（agent 定义模块）。"""
    obs: dict = {"situation_calls": [], "ainvoke_calls": []}

    async def fake_situation(schemas, scenario, *args, **kwargs):
        obs["situation_calls"].append([s["uuid"] for s in schemas])
        if situation is not None:
            raise situation
        return _synthesis_payload()

    async def fake_ainvoke(matrix, synthesis, **kwargs):
        obs["ainvoke_calls"].append({
            "matrix": matrix, "synthesis": synthesis, "kwargs": kwargs,
        })
        if ainvoke_result == "unset":
            return {"headline": "T-17 威胁重要（指数 0.72）",
                    "synthesis_text": "两目标观察侦察，全局威胁高。",
                    "analysis_md": "【全局态势】东侧警戒带无人机活动。【轮间变化】无。"}
        return ainvoke_result

    monkeypatch.setattr(sit_tools, "af_assess_situation", fake_situation)
    monkeypatch.setattr(sit_agent, "ainvoke_situation_agent", fake_ainvoke)
    return obs


class TestRouteToSituationAgent:
    async def test_success_returns_headline_and_analysis(self, monkeypatch):
        """正常路径：算子恰一次覆盖全窗目标；ainvoke 收 matrix+synthesis 且
        epilogue=False（回写去重守护——用户裁定锁定，防回退成带回写）。"""
        reg = await _seed_two_targets()
        obs = _install_mocks(monkeypatch)
        out = await sit_tools.route_to_situation_agent.ainvoke({})
        assert "## T-17 威胁重要" in out
        assert "两目标观察侦察，全局威胁高。" in out
        assert "【全局态势】东侧警戒带无人机活动。" in out
        assert obs["situation_calls"] == [["T-17", "T-21"]]
        assert len(obs["ainvoke_calls"]) == 1
        call = obs["ainvoke_calls"][0]
        assert set(call["matrix"]) == {"T-17", "T-21"}
        assert call["matrix"]["T-17"]["intentLabel"] == "观察侦察"
        assert call["matrix"]["T-17"]["status"] == "ok"
        assert call["synthesis"]["globalLevelLabel"] == "高"
        assert call["kwargs"] == {"epilogue": False}
        await reg.clear()

    async def test_empty_window_returns_notice(self, monkeypatch):
        """空窗与仅友方：提示文案，算子与智能体零调用。"""
        from app.agent.tracks.window import track_registry
        await track_registry.clear()
        obs = _install_mocks(monkeypatch)
        out = await sit_tools.route_to_situation_agent.ainvoke({})
        assert "无有效研判目标" in out and "⚠️" not in out
        assert obs["situation_calls"] == [] and obs["ainvoke_calls"] == []
        # 仅友方：入窗显示但不参与研判（research_targets_from_snap 过滤）
        from app.agent.tracks.schemas import UpstreamTargetIncrement
        now = int(time.time())
        await track_registry.append_batch([
            UpstreamTargetIncrement(
                uuid="F-01", t=now, type="boat", iff="friendly", rcs=0.2,
                longitude=121.60, latitude=31.20,
                altitude=0.0, speed=5.0, domain="surface",
            ),
            UpstreamTargetIncrement(
                uuid="F-01", t=now - 1, type="boat", iff="friendly", rcs=0.2,
                longitude=121.60, latitude=31.20,
                altitude=0.0, speed=5.0, domain="surface",
            ),
        ])
        out = await sit_tools.route_to_situation_agent.ainvoke({})
        assert "无有效研判目标" in out
        assert obs["situation_calls"] == [] and obs["ainvoke_calls"] == []
        await track_registry.clear()

    async def test_operator_error_degrades_to_fallback_llm(self, monkeypatch):
        """算子 OperatorError 镜像 _direct_round 不弃轮：matrix 全 failed +
        fallback_synthesis 仍喂智能体（LLM 仍研判）。"""
        reg = await _seed_two_targets()
        obs = _install_mocks(
            monkeypatch, situation=OperatorError("综合算子不可达"))
        out = await sit_tools.route_to_situation_agent.ainvoke({})
        assert "## T-17 威胁重要" in out  # LLM 路径正常出结论
        call = obs["ainvoke_calls"][0]
        assert all(m["status"] == "failed" for m in call["matrix"].values())
        assert call["synthesis"]["globalLevelLabel"] == "低"
        # 全 failed → fallback 全降级分支（无 ok 目标）：暂无有效结论 + 黄色告警
        assert call["synthesis"]["mainAttackText"] == "全域研判降级，暂无有效结论"
        assert any("态势算子降级" in a for a in call["synthesis"]["alerts"])
        await reg.clear()

    async def test_ainvoke_none_returns_deterministic_degraded(
        self, monkeypatch
    ):
        """ainvoke 契约返 None（LLM 失败不抛）→ 算子确定性结果降级文案。"""
        reg = await _seed_two_targets()
        _install_mocks(monkeypatch, ainvoke_result=None)
        out = await sit_tools.route_to_situation_agent.ainvoke({})
        assert out.startswith("⚠️ 综合态势研判降级")
        assert "全局威胁等级「高」" in out and "2 个" in out
        await reg.clear()

    async def test_unknown_exception_returns_warning(self, monkeypatch):
        """非 OperatorError（网络栈等）→ ⚠️ 异常文案，@tool 永不抛。"""
        reg = await _seed_two_targets()
        _install_mocks(monkeypatch, situation=RuntimeError("网络栈炸了"))
        out = await sit_tools.route_to_situation_agent.ainvoke({})
        assert out.startswith("⚠️ 综合态势研判异常")
        await reg.clear()

    async def test_tenant_ctx_missing_reraises(self, monkeypatch):
        """TenantContextMissingError 系统 bug：穿透不吞（@tool 铁律例外）。"""
        reg = await _seed_two_targets()

        class _BoomReg:
            async def snapshot(self, target_ids=None):
                raise TenantContextMissingError("ctx 未设置")

        monkeypatch.setattr(sit_tools, "track_registry", _BoomReg())
        with pytest.raises(TenantContextMissingError):
            await sit_tools.route_to_situation_agent.ainvoke({})
        await reg.clear()
