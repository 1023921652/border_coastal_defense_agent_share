"""直连研判循环单测（activator.run_maritime_direct_loop / _direct_round）。

覆盖：
- build_matrix_from_summaries 四态：summary 命中字段映射 / 窗口目标缺失降级
  快照（镜像 build_matrix 零值收敛）/ 空 synthesis 全降级 / 多余 uuid 忽略
- ainvoke_situation_agent defer_epilogue 双模式：True 后台化（返回即拿到
  parsed，回写未被阻塞）/ False 串行（graph 旧路径回归锚）
- _direct_round：成功轮（matrix ok + 推卡 + span）/ OperatorError 全降级
  推卡（card 必推，degradedTargets=全目标）/ 非 OperatorError 冒泡丢轮 /
  空窗返 0 / 推卡串行锁互斥（并发轮不交叠）
- 循环闸门：总开关关 / 近端无推送 → 不跑轮（照 test_tracks_activation 范式）

纯内存单测（mock 算子/智能体/落库，不触 MySQL/Redis/LLM；conftest
_isolate_c2 autouse 打桩 c2 推送与想定缓存）。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage

from app.agent.subagent.maritime import assembly as asm_mod
from app.agent.subagent.maritime import graph as graph_mod
from app.agent.subagent.situation_agent import agent as sag
from app.agent.tool._shared import operators as op_mod
from app.agent.tool._shared.exceptions import OperatorError
from app.agent.tracks import activator as act_mod
from app.agent.tracks.schemas import UpstreamTargetIncrement
from app.agent.tracks.window import track_registry
from app.c2 import client as c2_mod
from app.trace import recorder

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
async def _clean_direct_state():
    """隔离窗口 / auto-coa 记忆 / 活跃闸 / 后台任务集。"""
    await track_registry.clear()
    graph_mod.reset_auto_coa_state()
    act_mod._last_push_ts = 0.0
    yield
    await track_registry.clear()
    graph_mod.reset_auto_coa_state()
    act_mod._last_push_ts = 0.0
    tasks = set(act_mod._DIRECT_BG_TASKS)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _seed_registry(tids=("T-17", "T-21")):
    """窗口塞 n 个目标各 2 点（ts 相对当前时刻——写死历史时间跨天会被
    TTL 窗口清掉，append 返回 0 断言全崩，踩过的坑）。"""
    now = int(time.time())
    appended = 0
    for tid in tids:
        pts = [
            UpstreamTargetIncrement(
                uuid=tid, t=now - i, type="boat", iff="unknown", rcs=0.8,
                longitude=121.63, latitude=31.21, altitude=0.0, speed=5.14,
                domain="surface",
            )
            for i in range(2)
        ]
        appended += await track_registry.append_batch(pts)
    return appended


def _mk_target(tid="T-9", type_="boat", iff="unknown"):
    return {
        "uuid": tid,
        "schema": {"uuid": tid, "type": type_, "iff": iff},
        "latest": {"latitude": 31.21, "longitude": 121.63,
                   "speed": 5.14, "rcs": 0.8},
    }


def _mk_summary(tid="T-9"):
    return {
        "uuid": tid, "type": "uav", "typeLabel": "无人机", "iff": "hostile",
        "intent": {"primaryLabel": "抵近侦察", "primaryIntent": "recon",
                   "confidence": 0.72, "ambiguous": False},
        "threat": {"threatIndex": 0.81, "threatLevel": "high",
                   "levelLabel": "重要", "primaryAsset": "核电站"},
        "featuresSummary": {
            "zone": "核心禁区", "maneuverLabel": "蛇形机动", "domain": "air",
            "primaryAsset": {"name": "核电站", "cpa": 1200.0, "tcpa": 240.0},
        },
    }


# ============ build_matrix_from_summaries：四态 ============


class TestBuildMatrixFromSummaries:
    def test_ok_mapping(self):
        """summary 命中：字段映射正确 + status=ok。"""
        t = _mk_target("T-9")
        matrix = asm_mod.build_matrix_from_summaries(
            [t], {"targetSummaries": [_mk_summary("T-9")]}
        )
        m = matrix["T-9"]
        assert m["status"] == "ok"
        assert m["type"] == "uav" and m["typeLabel"] == "无人机"
        assert m["iff"] == "hostile"
        assert m["intentLabel"] == "抵近侦察" and m["primaryIntent"] == "recon"
        assert m["confidence"] == pytest.approx(0.72)
        assert m["ambiguous"] is False
        assert m["threatIndex"] == pytest.approx(0.81)
        assert m["threatLevel"] == "high" and m["threatLevelLabel"] == "重要"
        assert m["primaryAsset"] == "核电站"
        assert m["zone"] == "核心禁区" and m["maneuver"] == "蛇形机动"
        assert m["domain"] == "air"
        assert m["cpa"] == pytest.approx(1200.0)
        assert m["tcpa"] == pytest.approx(240.0)

    def test_missing_summary_degrades(self):
        """窗口目标在 summaries 缺失 → status=failed + 零值收敛（镜像
        build_matrix 降级默认），type/iff/typeLabel 回退窗口 schema。"""
        targets = [_mk_target("T-9"), _mk_target("T-21", type_="boat")]
        matrix = asm_mod.build_matrix_from_summaries(
            targets, {"targetSummaries": [_mk_summary("T-9")]}
        )
        m = matrix["T-21"]
        assert m["status"] == "failed"
        assert m["type"] == "boat" and m["typeLabel"] == "船"
        assert m["iff"] == "unknown"
        assert m["intentLabel"] == "意图待定" and m["primaryIntent"] == "unknown"
        assert m["confidence"] == 0.0 and m["ambiguous"] is False
        assert m["threatIndex"] == 0.0 and m["threatLevel"] == "low"
        assert m["threatLevelLabel"] == "低" and m["primaryAsset"] == ""
        assert m["zone"] == "远域（预警区外）" and m["maneuver"] == "常规航行"
        assert m["domain"] == "surface"
        assert m["cpa"] == 0.0 and m["tcpa"] == 0.0

    def test_empty_synthesis_all_degraded(self):
        """空 synthesis（OperatorError 降级路径复用）→ 全目标降级快照。"""
        matrix = asm_mod.build_matrix_from_summaries(
            [_mk_target("T-9"), _mk_target("T-21")], {}
        )
        assert set(matrix) == {"T-9", "T-21"}
        assert all(m["status"] == "failed" for m in matrix.values())
        matrix2 = asm_mod.build_matrix_from_summaries(
            [_mk_target("T-9")], {"targetSummaries": []}
        )
        assert matrix2["T-9"]["status"] == "failed"

    def test_extra_summary_uuid_ignored(self):
        """窗口为真相源：summary 多余 uuid 不进矩阵。"""
        matrix = asm_mod.build_matrix_from_summaries(
            [_mk_target("T-9")],
            {"targetSummaries": [_mk_summary("T-9"), _mk_summary("T-99")]},
        )
        assert set(matrix) == {"T-9"}


# ============ build_card_targets：解释面可选键（intentBetp/threatCriteria） ============


class TestBuildCardTargetsExplanation:
    def test_betp_criteria_pass_through(self):
        """summary 内嵌 betp/criteria → 卡项解释面两键：intentBetp 降序
        数组 + 中文 label + round(4)；threatCriteria 四中文键原序透传。"""
        summary = _mk_summary("T-9")
        summary["intent"]["betp"] = {
            "recon": 0.42123, "approach": 0.611234, "patrol": 0.102,
            "normal_transit": 0.0801, "shadowing": 0.0312, "evading": 0.0203,
            "suspicious": 0.01204, "confrontation": 0.008901,
        }
        summary["threat"]["criteria"] = {
            "目标能力": 0.72341, "意图威胁": 0.61562,
            "时空紧迫": 0.81234, "要地价值": 0.90012,
        }
        matrix = asm_mod.build_matrix_from_summaries(
            [_mk_target("T-9")], {"targetSummaries": [summary]}
        )
        items = asm_mod.build_card_targets(matrix, [summary], {"T-9": _mk_target("T-9")})
        item = items[0]
        assert [e["intent"] for e in item["intentBetp"]][:3] == [
            "approach", "recon", "patrol",
        ]
        assert item["intentBetp"][0]["label"] == "接近进入"
        assert item["intentBetp"][0]["p"] == pytest.approx(0.6112)
        ps = [e["p"] for e in item["intentBetp"]]
        assert ps == sorted(ps, reverse=True)
        assert len(item["intentBetp"]) == 8
        assert item["threatCriteria"] == {
            "目标能力": pytest.approx(0.7234), "意图威胁": pytest.approx(0.6156),
            "时空紧迫": pytest.approx(0.8123), "要地价值": pytest.approx(0.9001),
        }

    def test_explanation_keys_none_when_absent(self):
        """summary 无 betp/criteria（降级 / 旧算子）→ 两键 None；既有六键
        契约不受影响。"""
        summary = _mk_summary("T-9")
        matrix = asm_mod.build_matrix_from_summaries(
            [_mk_target("T-9")], {"targetSummaries": [summary]}
        )
        items = asm_mod.build_card_targets(matrix, [summary], {"T-9": _mk_target("T-9")})
        item = items[0]
        assert item["intentBetp"] is None and item["threatCriteria"] is None
        assert item["intentLabel"] == "抵近侦察"
        # 全降级（空 summaries）同样 None
        matrix2 = asm_mod.build_matrix_from_summaries([_mk_target("T-21")], {})
        items2 = asm_mod.build_card_targets(matrix2, [], {})
        assert items2[0]["intentBetp"] is None
        assert items2[0]["threatCriteria"] is None

    def test_betp_malformed_falls_back(self):
        """betp 非法类型（非 dict）→ intentBetp None 不抛（畸形输入防御）。"""
        summary = _mk_summary("T-9")
        summary["intent"]["betp"] = [0.1, 0.9]
        summary["threat"]["criteria"] = "bad"
        matrix = asm_mod.build_matrix_from_summaries(
            [_mk_target("T-9")], {"targetSummaries": [summary]}
        )
        items = asm_mod.build_card_targets(matrix, [summary], {"T-9": _mk_target("T-9")})
        assert items[0]["intentBetp"] is None
        assert items[0]["threatCriteria"] is None


# ============ defer_epilogue：回写/裁剪后台化双模式 ============


class TestDeferEpilogue:
    @staticmethod
    def _patch_agent(monkeypatch):
        class FakeAgent:
            async def ainvoke(self, messages, config):
                return {"messages": [AIMessage(content=json.dumps({
                    "headline": "测试标题", "synthesis_text": "【全局态势】测试文案。",
                }))]}

        async def fake_get():
            return FakeAgent()

        monkeypatch.setattr(sag, "get_situation_agent", fake_get)
        m_consult, m_supervisor, m_prune = AsyncMock(), AsyncMock(), AsyncMock()
        monkeypatch.setattr(sag, "_writeback_to_consult", m_consult)
        monkeypatch.setattr(sag, "_writeback_to_supervisor", m_supervisor)
        monkeypatch.setattr(sag, "prune_thread_memory", m_prune)
        return m_consult, m_supervisor, m_prune

    async def test_defer_true_backgrounds_epilogue(self, monkeypatch):
        """defer_epilogue=True：返回即拿到 parsed（回写未被阻塞），后台任务
        完成后三步各被调一次。"""
        m_consult, m_supervisor, m_prune = self._patch_agent(monkeypatch)
        parsed = await sag.ainvoke_situation_agent({}, {}, defer_epilogue=True)
        assert parsed is not None and parsed["headline"] == "测试标题"
        m_consult.assert_not_called()  # create_task 尚未获调度（无 await 让点）
        tasks = set(sag._EPILOGUE_TASKS)
        await asyncio.gather(*tasks)
        m_consult.assert_awaited_once()
        m_supervisor.assert_awaited_once()
        m_prune.assert_awaited_once()
        assert not sag._EPILOGUE_TASKS  # done_callback 已回收

    async def test_defer_false_serial(self, monkeypatch):
        """defer_epilogue=False（默认）：串行 await，返回前三步已完成（graph
        旧路径回归锚）。"""
        m_consult, m_supervisor, m_prune = self._patch_agent(monkeypatch)
        parsed = await sag.ainvoke_situation_agent({}, {})
        assert parsed is not None
        m_consult.assert_awaited_once()
        m_supervisor.assert_awaited_once()
        m_prune.assert_awaited_once()
        assert not sag._EPILOGUE_TASKS


# ============ _direct_round：成功 / 降级 / 异常 / 空窗 ============


def _patch_round_deps(monkeypatch, *, synthesis=None, error=None,
                      agent_result=None):
    """打桩直连轮外部依赖：算子（成功返 synthesis / 失败抛 error）、态势
    智能体（返 agent_result，默认 None=模板降级）、auto-coa（no-op 防触真
    service）、落库与取号（内存版）。c2 推送由 conftest _isolate_c2 打桩。
    """
    if error is not None:
        async def fake_op(schemas, scenario):
            raise error
    else:
        async def fake_op(schemas, scenario):
            return synthesis

    monkeypatch.setattr(op_mod, "af_assess_situation", fake_op)

    async def fake_agent(matrix, synthesis, *, defer_epilogue=False):
        return agent_result

    monkeypatch.setattr(sag, "ainvoke_situation_agent", fake_agent)

    async def noop_coa(matrix):
        return None

    monkeypatch.setattr(graph_mod, "maybe_auto_coa", noop_coa)

    saved: list[dict] = []
    sid_seq = iter(range(101, 999))

    async def fake_save(card):
        saved.append(dict(card))

    async def fake_sid():
        return str(next(sid_seq))

    monkeypatch.setattr(asm_mod, "save_card", fake_save)
    monkeypatch.setattr(asm_mod, "new_situation_id", fake_sid)
    return saved


async def _drain_bg():
    tasks = set(act_mod._DIRECT_BG_TASKS)
    if tasks:
        await asyncio.gather(*tasks)


class TestDirectRound:
    async def test_success_round(self, monkeypatch):
        """成功轮：matrix 全 ok、推卡一次、span 齐（tracks_window /
        activate_situation_agent / maritime_analyze / maritime_round）。"""
        await _seed_registry(("T-17", "T-21"))
        synthesis = {
            "globalThreatLevel": "high", "globalLevelLabel": "重要",
            "mainAttackText": "两目标持续抵近", "priorityOrder": ["T-17", "T-21"],
            "assetThreats": {}, "alerts": [],
            "targetSummaries": [_mk_summary("T-17"), _mk_summary("T-21")],
        }
        _patch_round_deps(monkeypatch, synthesis=synthesis)
        recorder.reset_for_test()
        try:
            n = await act_mod._direct_round()
            await _drain_bg()
            buffer = list(recorder._BUFFER)
        finally:
            recorder.reset_for_test()
        assert n == 2
        assert c2_mod.push_situation.await_count == 1
        card = c2_mod.push_situation.call_args[0][0]
        assert card["degradedTargets"] == []
        assert len(card["targets"]) == 2
        tg = card["targets"][0]
        assert tg["status"] == "ok" and tg["threatLevel"] == "high"
        assert tg["type"] == "uav" and tg["iff"] == "hostile"
        # position 取窗口最新点（targets_meta latest），非算子返回
        assert tg["position"]["longitude"] == pytest.approx(121.63)
        ifaces = {s["interface"] for s in buffer}
        assert {"tracks_window", "scenario_context",
                "activate_situation_agent", "maritime_analyze",
                "maritime_round"} <= ifaces

    async def test_operator_error_degrades_but_pushes(self, monkeypatch):
        """OperatorError → 全降级继续本轮：card 必推、degradedTargets=全
        目标、synthesis 规则估算（「全域研判降级」）、targets 零值收敛。"""
        await _seed_registry(("T-17", "T-21"))
        _patch_round_deps(monkeypatch, error=OperatorError("算子不可达"))
        recorder.reset_for_test()
        try:
            n = await act_mod._direct_round()
            await _drain_bg()
        finally:
            recorder.reset_for_test()
        assert n == 2  # 降级轮照常完成
        assert c2_mod.push_situation.await_count == 1
        card = c2_mod.push_situation.call_args[0][0]
        assert sorted(card["degradedTargets"]) == ["T-17", "T-21"]
        assert "全域研判降级" in card["synthesis"]["mainAttackText"]
        assert card["synthesis"]["globalThreatLevel"] == "low"
        for tg in card["targets"]:
            assert tg["status"] == "failed"
            assert tg["threatIndex"] == 0.0 and tg["threatLevel"] == "low"
            assert tg["intentLabel"] == "意图待定"

    async def test_non_operator_error_raises_without_push(self, monkeypatch):
        """非 OperatorError → 冒泡（闸④ WARN 丢轮），本轮无卡——与旧链
        assemble_node 只捕 OperatorError 的语义一致。"""
        await _seed_registry(("T-17",))
        _patch_round_deps(monkeypatch, error=RuntimeError("意外炸了"))
        with pytest.raises(RuntimeError):
            await act_mod._direct_round()
        await _drain_bg()
        assert c2_mod.push_situation.await_count == 0

    async def test_empty_window_returns_zero(self, monkeypatch):
        """空窗（无研判目标）→ 返 0 不打轮（不触算子）。"""
        called = []

        async def fake_op(schemas, scenario):
            called.append(True)
            return {}

        monkeypatch.setattr(op_mod, "af_assess_situation", fake_op)
        assert await act_mod._direct_round() == 0
        assert called == []

    async def test_push_serialized_across_rounds(self, monkeypatch):
        """推卡串行锁：两轮并发的推卡任务互斥不交叠（防 new_situation_id
        取同号互踩 / 乱序推卡）。"""
        await _seed_registry(("T-17", "T-21"))
        synthesis = {"targetSummaries": [_mk_summary("T-17"), _mk_summary("T-21")]}
        _patch_round_deps(monkeypatch, synthesis=synthesis)
        active = 0
        overlaps: list[bool] = []

        async def probe_assemble(**kw):
            nonlocal active
            active += 1
            if active > 1:
                overlaps.append(True)
            await asyncio.sleep(0.05)  # 拉长推卡窗口制造交叠机会
            active -= 1
            return {"situationId": "1", "headline": "x"}, "md"

        monkeypatch.setattr(asm_mod, "assemble_and_publish", probe_assemble)
        await asyncio.gather(act_mod._direct_round(), act_mod._direct_round())
        await _drain_bg()
        assert not overlaps


# ============ 循环闸门（照 test_tracks_activation 范式） ============


async def _run_loop_briefly(monkeypatch, *, rounds, enabled=True,
                            maintain_result=True, fresh_push=True):
    """起直连循环跑 ~0.2s 后取消（fake 轮内 sleep(0) 让点，防零耗时轮
    把事件循环饿死 cancel 不进）。"""
    async def fake_round():
        await asyncio.sleep(0)  # 必须让点：否则热转饿死事件循环
        rounds.append(True)
        return 1

    async def fake_acquire():
        return True

    async def fake_maintain(active):
        return maintain_result

    async def fake_release():
        pass

    monkeypatch.setattr(act_mod, "_direct_round", fake_round)
    monkeypatch.setattr(act_mod, "_acquire_worker_lock", fake_acquire)
    monkeypatch.setattr(act_mod, "_maintain_worker_lock", fake_maintain)
    monkeypatch.setattr(act_mod, "_release_worker_lock", fake_release)
    monkeypatch.setattr(act_mod.settings, "tracks_direct_loop_idle_sec", 0.02)
    monkeypatch.setattr(act_mod.settings, "tracks_auto_activation_enabled", enabled)
    monkeypatch.setattr(act_mod.settings, "tracks_push_fresh_sec", 10.0)
    if fresh_push:
        act_mod.mark_push_received()
    else:
        act_mod._last_push_ts = 0.0
    task = asyncio.create_task(act_mod.run_maritime_direct_loop())
    await asyncio.sleep(0.2)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class TestDirectLoopGates:
    async def test_loop_runs_when_active_and_fresh(self, monkeypatch):
        """开关开 + 锁持有 + 近端刚收包 → 连续跑轮（≥2）。"""
        rounds: list[bool] = []
        await _run_loop_briefly(monkeypatch, rounds=rounds)
        assert len(rounds) >= 2

    async def test_loop_disabled_flag_skips(self, monkeypatch):
        """闸①总开关关 → 不跑轮。"""
        rounds: list[bool] = []
        await _run_loop_briefly(monkeypatch, rounds=rounds, enabled=False)
        assert rounds == []

    async def test_loop_passive_skips(self, monkeypatch):
        """闸②锁易主 → passive 不跑轮。"""
        rounds: list[bool] = []
        await _run_loop_briefly(monkeypatch, rounds=rounds, maintain_result=False)
        assert rounds == []

    async def test_loop_stale_push_skips(self, monkeypatch):
        """闸③近端无收包 → 不跑轮（停推即静默）。"""
        rounds: list[bool] = []
        await _run_loop_briefly(monkeypatch, rounds=rounds, fresh_push=False)
        assert rounds == []
