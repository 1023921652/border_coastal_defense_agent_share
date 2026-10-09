"""算子服务单元测试：coa 规则路径 / schema 严格性 / LLM 解析防御与重问逻辑。"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.format import format_matrix, format_window
from app.llm import OperatorLLMError, _extract_json, chat_json
from app.operators.coa import _COA_TABLE, build_coa
from app.schemas import (
    CoaRequest,
    IntentResponse,
    SynthesisRequest,
    TargetAssessment,
    ThreatRequest,
    TrackPoint,
)


def _point(**kw) -> TrackPoint:
    base = dict(target_id="T-1", lon=121.5, lat=31.2, sog=5.0, cog=90.0,
                ts="2026-10-08T15:00:00+08:00")
    base.update(kw)
    return TrackPoint(**base)


# ============ coa 规则模板 ============


@pytest.mark.parametrize("level", ["low", "medium", "high", "critical"])
def test_coa_all_levels(level):
    resp = build_coa(CoaRequest(target_id="T-17", threat_level=level, zone="测试区"))
    assert resp.actions, f"{level} 应有处置行动"
    assert resp.constraints, f"{level} 应有约束条件"
    assert all("T-17" in a for a in resp.actions[1:]), "行动应带目标 ID"
    assert resp.actions[0] == "处置区域：测试区"
    # 表模板不被污染（浅拷贝生效）
    assert _COA_TABLE[level].actions[0] != resp.actions[1] or "[T-17]" in resp.actions[1]


def test_coa_no_zone():
    resp = build_coa(CoaRequest(target_id="T-1", threat_level="low"))
    assert not any(a.startswith("处置区域") for a in resp.actions)


# ============ schema 严格性 ============


def test_track_point_extra_forbid():
    with pytest.raises(ValidationError):
        _point(unknown_field=1)


def test_track_point_bounds():
    with pytest.raises(ValidationError):
        _point(lon=200)
    with pytest.raises(ValidationError):
        _point(lat=95)


def test_intent_response_enum_guard():
    IntentResponse(intent="正常过境", confidence=0.9)
    with pytest.raises(ValidationError):
        IntentResponse(intent="编造意图", confidence=0.9)
    with pytest.raises(ValidationError):
        IntentResponse(intent="正常过境", confidence=1.5)


def test_threat_request_requires_intent():
    with pytest.raises(ValidationError):
        ThreatRequest(target_id="T-1", track_window=[_point()], intent_result=None)


def test_synthesis_request_min_targets():
    with pytest.raises(ValidationError):
        SynthesisRequest(targets=[])


# ============ format 工具 ============


def test_format_window_omits_old_points():
    points = [_point(ts=f"2026-10-08T15:00:{i:02d}+08:00") for i in range(50)]
    text = format_window(points, max_lines=10)
    assert "前 40 点省略" in text
    assert text.count("\n") == 10  # 省略行 + 10 点


def test_format_window_tags():
    text = format_window([_point(anomaly_tags=["speed_surge", "geo_violation"])])
    assert "[speed_surge,geo_violation]" in text


def test_format_matrix_degraded():
    t = TargetAssessment(target_id="T-1", status="failed")
    assert "研判降级" in format_matrix([t])


# ============ llm.py 解析防御与重问 ============


def test_extract_json_strips_fences():
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('  {"a": 1}  ') == {"a": 1}


def test_extract_json_plain_invalid():
    with pytest.raises(json.JSONDecodeError):
        _extract_json("不是 JSON")


async def test_chat_json_validates_and_reasks(monkeypatch):
    """第一次输出违规枚举 → 重问 → 第二次合法 → 返回。"""
    calls: list[str] = []

    async def fake_chat(system: str, user: str) -> str:
        calls.append(user)
        if len(calls) == 1:
            return json.dumps({"intent": "编造意图", "confidence": 0.5})
        return json.dumps({"intent": "正常过境", "confidence": 0.8})

    monkeypatch.setattr("app.llm._chat_with_retry", fake_chat)
    resp = await chat_json(system="s", user="u", schema=IntentResponse)
    assert resp.intent == "正常过境"
    assert len(calls) == 2
    assert "未通过 schema 校验" in calls[1], "重问时须带上校验错误"


async def test_chat_json_fails_after_two_attempts(monkeypatch):
    async def fake_chat(system: str, user: str) -> str:
        return "not-json"

    monkeypatch.setattr("app.llm._chat_with_retry", fake_chat)
    with pytest.raises(OperatorLLMError, match="两次未通过校验"):
        await chat_json(system="s", user="u", schema=IntentResponse)
