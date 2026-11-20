# alatest_round_outputs / arecent_summaries 单测（真 DB：经 conftest 全表
# TRUNCATE 隔离；插入走 abatch_insert DB 形态行，验证 HUD 研判轮全景查询的
# 拆装契约——intents/threats 按目标索引、失败 span 跳过、agent_card、
# spans 流水与 arecent 的 agent+interface 过滤/反序/limit）。
from __future__ import annotations

from app.core.config import settings
from app.core.time import now_bj_naive
from app.trace import repository as trace_repository

_EID = settings.tracks_system_tenant_id


def _row(**kw) -> dict:
    base = {
        "trace_id": None,
        "stage_no": 2,
        "agent": "research",
        "interface": "x",
        "name": "x",
        "target_id": None,
        "task_id": None,
        "ok": True,
        "duration_ms": 10,
        "input_summary": None,
        "output_summary": None,
        "error_text": None,
        "payload_json": None,
        "enterprise_id": _EID,
        "ts": now_bj_naive(),
    }
    base.update(kw)
    return base


async def _insert_round(trace_id: str, *, with_failure: bool = False) -> None:
    """插一轮完整研判 span 序列（6+2N 条根范；stage 值按六阶段叙事口径）：
    supervisor_dispatch/tracks_window=Ⅰ(1)、意图/威胁算子=Ⅱ(2)、
    态势算子/研判收尾/智能体/推卡=Ⅲ(3)。"""
    rows = [
        _row(trace_id=trace_id, interface="supervisor_dispatch",
             agent="supervisor", stage_no=1),
        _row(trace_id=trace_id, interface="maritime_round", stage_no=2),
        _row(trace_id=trace_id, interface="tracks_window", stage_no=1),
        _row(
            trace_id=trace_id, interface="assess_intent", agent="operator",
            stage_no=2, target_id="T-17",
            payload_json={"response": {"tid": "T-17", "intent": {"betp": {}}}},
        ),
        _row(
            trace_id=trace_id, interface="evaluate_threat", agent="operator",
            stage_no=2, target_id="T-17",
            payload_json={"response": {"tid": "T-17", "threat": {"threat_index": 0.8}}},
        ),
        _row(trace_id=trace_id, interface="assess_situation", agent="operator", stage_no=3),
        _row(trace_id=trace_id, interface="maritime_analyze", stage_no=3),
        _row(
            trace_id=trace_id, interface="maritime_agent", stage_no=3,
            payload_json={"response": {"headline": "h", "synthesis_text": "s"}},
        ),
        _row(trace_id=trace_id, interface="c2_push_situation", agent="c2", stage_no=3),
    ]
    if with_failure:
        rows.append(
            _row(
                trace_id=trace_id, interface="assess_intent", agent="operator",
                stage_no=2, target_id="T-99", ok=False, error_text="operator 502",
                payload_json={"error": "operator 502"},  # 失败 span 无 response 键
            )
        )
    await trace_repository.abatch_insert(rows)


async def test_alatest_round_outputs_assembly():
    """拆装契约：最新轮选取 / intents·threats 按目标索引 / 失败 span 跳过 /
    agent_card / spans 流水字段与顺序 / round_ts。"""
    await _insert_round("maritime-graph-old")   # 更旧一轮
    await _insert_round("maritime-graph-new", with_failure=True)

    r = await trace_repository.alatest_round_outputs()
    assert r is not None
    assert r["trace_id"] == "maritime-graph-new"
    # intents/threats：仅 ok 且 payload.response 存在的目标；失败 T-99 跳过
    assert set(r["intents"]) == {"T-17"}
    assert r["intents"]["T-17"]["intent"] == {"betp": {}}
    assert set(r["threats"]) == {"T-17"}
    assert r["threats"]["T-17"]["threat"]["threat_index"] == 0.8
    # agent_card = maritime_agent response 两键
    assert r["agent_card"] == {"headline": "h", "synthesis_text": "s"}
    # spans：全轮流水（含失败行）按 id 升序，摘要字段无 payload；
    # 轮首是主控调度叙事 span（supervisor_dispatch），轮末是失败补插意图 span
    interfaces = [s["interface"] for s in r["spans"]]
    assert interfaces[0] == "supervisor_dispatch"
    assert interfaces[1] == "maritime_round"
    assert interfaces[-1] == "assess_intent"
    assert len(r["spans"]) == 10
    failed = [s for s in r["spans"] if not s["ok"]]
    assert len(failed) == 1 and failed[0]["target_id"] == "T-99"
    # stage 六阶段叙事口径守护（Ⅱ意图/威胁、Ⅲ综合链）
    stage_of = {s["interface"]: s["stage_no"] for s in r["spans"]
                if s["interface"] in ("supervisor_dispatch", "tracks_window",
                                      "assess_situation", "maritime_analyze",
                                      "maritime_agent", "c2_push_situation")}
    assert stage_of == {
        "supervisor_dispatch": 1, "tracks_window": 1, "assess_situation": 3,
        "maritime_analyze": 3, "maritime_agent": 3, "c2_push_situation": 3,
    }
    assert all(set(s) == {"interface", "name", "stage_no", "agent",
                          "target_id", "ok", "duration_ms",
                          "output_summary", "ts"} for s in r["spans"])
    assert r["round_ts"] is not None


async def test_atraces_root_summary_prefers_round_root():
    """L1 根摘要：轮次根（maritime_round）优先命中——first_id 是轮首叙事
    span（supervisor_dispatch）时不得抢走根摘要（防丢研判结论）；
    无轮次根的链路回退 first_id（叙事 span 兜底可见）。"""
    await _insert_round("maritime-graph-root")
    await trace_repository.abatch_insert([
        _row(trace_id="loose-1", interface="supervisor_dispatch",
             agent="supervisor", stage_no=1),
        _row(trace_id="loose-1", interface="tracks_window", stage_no=1),
    ])

    traces = await trace_repository.atraces(5)
    by_tid = {t["trace_id"]: t for t in traces}
    assert set(by_tid) == {"maritime-graph-root", "loose-1"}
    main = by_tid["maritime-graph-root"]
    assert main["root_interface"] == "maritime_round"
    assert main["stages"] == [1, 2, 3]
    assert main["span_count"] == 9  # 8 环节 + supervisor_dispatch
    loose = by_tid["loose-1"]
    assert loose["root_interface"] == "supervisor_dispatch"  # first_id 兜底


async def test_alatest_round_outputs_empty():
    """空表返 None（端点转空态）。"""
    assert await trace_repository.alatest_round_outputs() is None


async def test_arecent_summaries_filters_order_limit():
    """agent+interface 过滤 / id 反序 / limit 截断。"""
    rows = [
        _row(agent="research", interface="maritime_round"),        # 非 maritime_agent 排除
        _row(agent="research", interface="maritime_agent",
             output_summary="headline-1"),
        _row(agent="plan", interface="coa_round", stage_no=4,
             output_summary="方案已下发"),
        _row(agent="report", interface="report_round", stage_no=6,
             output_summary="简报完成"),
        _row(agent="research", interface="tracks_window", stage_no=1),  # 排除
        _row(agent="research", interface="maritime_agent",
             output_summary="headline-2"),
        _row(agent="c2", interface="c2_push_situation", stage_no=3),    # agent 不符排除
    ]
    await trace_repository.abatch_insert(rows)

    broadcasts = await trace_repository.arecent_summaries(
        ["research"], ["maritime_agent"], 8
    )
    # 反序（后插的 headline-2 在前）且只含 maritime_agent
    assert [b["output_summary"] for b in broadcasts] == ["headline-2", "headline-1"]
    assert all(set(b) == {"interface", "ts", "ok", "duration_ms", "output_summary"}
               for b in broadcasts)

    demand = await trace_repository.arecent_summaries(
        ["plan", "report"], ["coa_round", "report_round"], 6
    )
    assert [d["interface"] for d in demand] == ["report_round", "coa_round"]

    # limit 截断
    limited = await trace_repository.arecent_summaries(
        ["research"], ["maritime_agent"], 1
    )
    assert len(limited) == 1 and limited[0]["output_summary"] == "headline-2"
