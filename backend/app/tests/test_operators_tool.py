"""op_intent / op_threat（app/agent/tool/operators.py，主控手工单目标研判
工具）单测：正常路径 / 无在窗航迹 / 算子失败降级 / 单调性（op_intent 不触
威胁算子）/ op_threat 可重入（不预调意图算子，第三参 None 由算子内部自算
——用户裁定锁定，防回退成串行回灌）/ TenantContextMissingError 穿透 /
未知异常 ⚠️。

纯内存单测（算子 mock 在 operators 模块命名空间；registry 用真单例 +
当前时刻 seed）。scenario 走 conftest _isolate_c2 预填缓存（零真网）。
pytestmark no_db_reset 跳过 conftest 全表 TRUNCATE。
"""
from __future__ import annotations

import time

import pytest

from app.agent.tool import operators as ops
from app.agent.tool._shared.exceptions import (
    OperatorError,
    TenantContextMissingError,
)

pytestmark = pytest.mark.no_db_reset


async def _seed_target(uuid: str = "T-17"):
    """窗口塞单目标 2 点（当前时刻——写死历史时间跨天被 TTL 清掉的坑）。"""
    from app.agent.tracks.schemas import UpstreamTargetIncrement
    from app.agent.tracks.window import track_registry
    await track_registry.clear()
    now = int(time.time())
    pts = [
        UpstreamTargetIncrement(
            uuid=uuid, t=now + dt, type="uav", iff="unknown", rcs=0.4,
            longitude=121.63, latitude=31.21,
            altitude=100.0, speed=30.0, domain="air",
        )
        for dt in (-1, 0)
    ]
    await track_registry.append_batch(pts)
    return track_registry


def _intent_payload(tid: str) -> dict:
    return {
        "uuid": tid,
        "intent": {"primaryIntent": "recon", "primaryLabel": "观察侦察",
                   "confidence": 0.86, "ambiguous": False},
        "featuresSummary": {
            "position": [121.63, 31.21], "speed": 30.0, "headingDeg": 300.0,
            "zone": "警戒带", "maneuverLabel": "盘旋机动",
            "primaryAsset": {"name": "指挥中心", "cpa": 5200.0, "tcpa": 420.0},
            "domain": "air",
        },
    }


def _threat_payload(tid: str) -> dict:
    return {
        "uuid": tid,
        "threat": {
            "threatIndex": 0.72, "threatLevel": "high", "levelLabel": "重要",
            "primaryAsset": "指挥中心",
            "criteria": {"目标能力": 0.7, "意图威胁": 0.8,
                         "时空紧迫": 0.6, "要地价值": 0.9},
        },
        "intent": {"primaryIntent": "recon", "primaryLabel": "观察侦察",
                   "confidence": 0.86, "ambiguous": False},
        "featuresSummary": _intent_payload(tid)["featuresSummary"],
    }


def _install_mocks(monkeypatch):
    """mock 两算子（operators 命名空间）；返回调用观测（含 threat 第三参）。"""
    obs = {"intent_calls": [], "threat_calls": []}

    async def fake_intent(schema, scenario):
        obs["intent_calls"].append(schema["uuid"])
        return _intent_payload(schema["uuid"])

    async def fake_threat(schema, scenario, intent_result=None):
        obs["threat_calls"].append((schema["uuid"], intent_result))
        return _threat_payload(schema["uuid"])

    monkeypatch.setattr(ops, "af_assess_intent", fake_intent)
    monkeypatch.setattr(ops, "af_evaluate_threat", fake_threat)
    return obs


class TestOpIntent:
    async def test_normal_path(self, monkeypatch):
        reg = await _seed_target("T-17")
        obs = _install_mocks(monkeypatch)
        out = await ops.op_intent.ainvoke({"target_id": "T-17"})
        assert "T-17 意图研判" in out
        assert "观察侦察" in out and "置信度 0.86" in out
        assert "盘旋机动" in out and "警戒带" in out
        assert "CPA 5200m / TCPA 420s" in out
        # 算子收到的是窗口组装的真实 schema（uuid 正确）
        assert obs["intent_calls"] == ["T-17"]
        await reg.clear()

    async def test_single_call_no_threat(self, monkeypatch):
        """单调性：op_intent 只调意图算子，不触威胁算子。"""
        reg = await _seed_target("T-17")
        obs = _install_mocks(monkeypatch)
        await ops.op_intent.ainvoke({"target_id": "T-17"})
        assert obs["threat_calls"] == []
        await reg.clear()

    async def test_target_not_in_window(self, monkeypatch):
        reg = await _seed_target("T-17")
        _install_mocks(monkeypatch)
        out = await ops.op_intent.ainvoke({"target_id": "T-99"})
        assert out.startswith("⚠️ 意图研判失败")
        assert "无在窗航迹" in out
        await reg.clear()

    async def test_operator_error(self, monkeypatch):
        reg = await _seed_target("T-17")

        async def boom(schema, scenario):
            raise OperatorError("算子服务不可达")

        monkeypatch.setattr(ops, "af_assess_intent", boom)
        out = await ops.op_intent.ainvoke({"target_id": "T-17" })
        assert out.startswith("⚠️ 意图研判失败") and "算子服务不可达" in out
        await reg.clear()

    async def test_tenant_ctx_missing_reraises(self, monkeypatch):
        reg = await _seed_target("T-17")

        async def boom(schema, scenario):
            raise TenantContextMissingError("ctx 未设置")

        monkeypatch.setattr(ops, "af_assess_intent", boom)
        with pytest.raises(TenantContextMissingError):
            await ops.op_intent.ainvoke({"target_id": "T-17"})
        await reg.clear()

    async def test_unknown_exception_degrades(self, monkeypatch):
        reg = await _seed_target("T-17")

        async def boom(schema, scenario):
            raise RuntimeError("网络栈炸了")

        monkeypatch.setattr(ops, "af_assess_intent", boom)
        out = await ops.op_intent.ainvoke({"target_id": "T-17"})
        assert out.startswith("⚠️ 意图研判异常")
        await reg.clear()


class TestOpThreat:
    async def test_normal_path(self, monkeypatch):
        reg = await _seed_target("T-21")
        obs = _install_mocks(monkeypatch)
        out = await ops.op_threat.ainvoke({"target_id": "T-21"})
        assert "T-21 威胁评估" in out
        assert "威胁指数：0.72/1.00" in out and "重要" in out
        assert "目标能力 0.70" in out and "意图威胁 0.80" in out
        assert "观察侦察" in out  # 算子返回内含意图结论
        assert "CPA 5200m / TCPA 420s" in out
        assert obs["threat_calls"] and obs["threat_calls"][0][0] == "T-21"
        await reg.clear()

    async def test_reentrant_no_intent_precall(self, monkeypatch):
        """可重入回归守护（用户裁定锁定）：op_threat 不预调意图算子，
        af_evaluate_threat 第三参恒 None（意图由威胁算子内部自算）——
        防未来被改成串行回灌。"""
        reg = await _seed_target("T-21")
        obs = _install_mocks(monkeypatch)
        await ops.op_threat.ainvoke({"target_id": "T-21"})
        assert obs["intent_calls"] == []
        assert obs["threat_calls"] == [("T-21", None)]
        await reg.clear()

    async def test_target_not_in_window(self, monkeypatch):
        reg = await _seed_target("T-21")
        _install_mocks(monkeypatch)
        out = await ops.op_threat.ainvoke({"target_id": "T-99"})
        assert out.startswith("⚠️ 威胁评估失败")
        assert "无在窗航迹" in out
        await reg.clear()

    async def test_operator_error(self, monkeypatch):
        reg = await _seed_target("T-21")

        async def boom(schema, scenario, intent_result=None):
            raise OperatorError("威胁算子超时")

        monkeypatch.setattr(ops, "af_evaluate_threat", boom)
        out = await ops.op_threat.ainvoke({"target_id": "T-21"})
        assert out.startswith("⚠️ 威胁评估失败") and "威胁算子超时" in out
        await reg.clear()

    async def test_tenant_ctx_missing_reraises(self, monkeypatch):
        reg = await _seed_target("T-21")

        async def boom(schema, scenario, intent_result=None):
            raise TenantContextMissingError("ctx 未设置")

        monkeypatch.setattr(ops, "af_evaluate_threat", boom)
        with pytest.raises(TenantContextMissingError):
            await ops.op_threat.ainvoke({"target_id": "T-21"})
        await reg.clear()

    async def test_unknown_exception_degrades(self, monkeypatch):
        reg = await _seed_target("T-21")

        async def boom(schema, scenario, intent_result=None):
            raise RuntimeError("序列化失败")

        monkeypatch.setattr(ops, "af_evaluate_threat", boom)
        out = await ops.op_threat.ainvoke({"target_id": "T-21"})
        assert out.startswith("⚠️ 威胁评估异常")
        await reg.clear()
