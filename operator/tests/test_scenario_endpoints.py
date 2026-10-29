"""想定/知识库分发端点测试：GET scenario/knowledge 契约 + 文件模式 fail-fast
+ 全局异常处理。

覆盖：
- 两端点 200 + version + data 过 pydantic 校验（与四算子共用同一契约）
- 契约闭环：GET 拉到的 data 直接作为算子端点输入可跑通（真相源与算子同构）
- 分发即深拷贝：篡改首次响应不影响后续响应（HTTP 序列化天然隔离）
- 文件模式：好文件生效 / 坏文件启动 RuntimeError（fail-fast）
- 全局 exception handler：未捕获异常统一 500 结构
"""
from __future__ import annotations

import importlib
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import knowledge
from app.config import settings
from app.main import app
from app.schemas import DefenseKnowledge, Scenario

client = TestClient(app)
# 全局 Exception handler 生效需要关闭 TestClient 的异常透传
client_no_raise = TestClient(app, raise_server_exceptions=False)


# ============ 端点契约 ============


def test_scenario_endpoint_contract():
    resp = client.get("/v1/operators/scenario")
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["version"], str) and body["version"]
    Scenario.model_validate(body["data"])  # 与算子端点共用契约，非法即抛


def test_knowledge_endpoint_contract():
    resp = client.get("/v1/operators/knowledge")
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["version"], str) and body["version"]
    DefenseKnowledge.model_validate(body["data"])


def test_endpoint_data_matches_source():
    """端点数据与真相源一致（常量模式）。

    对比基准取「常量经模型校验后的 dump」而非原始 dict——HTTP 序列化会补全
    可选字段的默认值（如 zone 的 center=None），与手写常量字面不等价。
    """
    body = client.get("/v1/operators/scenario").json()
    assert body["data"] == Scenario.model_validate(
        knowledge.DEFAULT_SCENARIO
    ).model_dump()
    kb = client.get("/v1/operators/knowledge").json()
    assert kb["data"] == DefenseKnowledge.model_validate(
        knowledge.DEFAULT_DEFENSE_KNOWLEDGE
    ).model_dump()


def test_dispatch_is_isolated():
    """分发即深拷贝：篡改首次响应体不影响下一次响应（防调用方污染真相源）。"""
    r1 = client.get("/v1/operators/scenario").json()
    r1["data"]["assets"][0]["name"] = "已被篡改"
    r1["data"]["zones"].clear()
    r2 = client.get("/v1/operators/scenario").json()
    assert r2["data"]["assets"][0]["name"] == "指挥中心"
    assert len(r2["data"]["zones"]) == 2


def test_health_exposes_versions():
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["scenario_version"] == knowledge.SCENARIO_VERSION
    assert body["knowledge_version"] == knowledge.KNOWLEDGE_VERSION


# ============ 契约闭环：GET data 直接喂四算子 ============


def _target() -> dict:
    """2 点直线逼近目标（hostile 快艇）。"""
    return {
        "id": "T-01",
        "name": "不明快艇",
        "type": "missile_boat",
        "iff": "hostile",
        "rcs": 0.4,
        "track": [
            {"t": 0, "x": 9.0, "y": -5.0, "alt": 0.0, "speed": 20.0},
            {"t": 10, "x": 7.0, "y": -3.5, "alt": 0.0, "speed": 20.0},
        ],
    }


def test_closed_loop_intent():
    scenario = client.get("/v1/operators/scenario").json()["data"]
    resp = client.post(
        "/v1/operators/assess-intent", json={"target": _target(), "scenario": scenario}
    )
    assert resp.status_code == 200
    assert resp.json()["intent"]["primary_intent"]


def test_closed_loop_plan_generation():
    """方案算子同时消费 scenario + knowledge 两路 GET data——最重的契约闭环。"""
    scenario = client.get("/v1/operators/scenario").json()["data"]
    knowledge_data = client.get("/v1/operators/knowledge").json()["data"]
    resp = client.post(
        "/v1/operators/plan-generation",
        json={
            "targets": [_target()],
            "scenario": scenario,
            "knowledge": knowledge_data,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["plan_text"]


# ============ 文件模式（fail-fast）============

_GOOD_FILE_SCENARIO = {
    "center": [0.0, 0.0],
    "assets": [
        {"name": "文件要地", "x": 1.0, "y": 1.0, "importance": 0.9, "alert_radius": 6.0},
    ],
    "border": [[-5.0, -5.0], [5.0, -5.0]],
    "name": "文件想定",
}


def _reload_knowledge():
    return importlib.reload(importlib.import_module("app.knowledge"))


@pytest.mark.parametrize(
    "content,label",
    [
        ('{"not": "a scenario"}', "校验失败"),   # 合法 JSON 但缺必填字段
        ("{broken json", "解析失败"),            # JSON 语法错
    ],
)
def test_file_mode_bad_data_fail_fast(tmp_path, monkeypatch, content, label):
    bad = tmp_path / "bad.json"
    bad.write_text(content, encoding="utf-8")
    monkeypatch.setattr(settings, "scenario_file", str(bad))
    try:
        with pytest.raises(RuntimeError, match=label):
            _reload_knowledge()
    finally:
        monkeypatch.undo()
        _reload_knowledge()  # 恢复常量模式，防污染其它测试


def test_file_mode_missing_file_fail_fast(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "scenario_file", str(tmp_path / "nope.json"))
    try:
        with pytest.raises(RuntimeError, match="不存在"):
            _reload_knowledge()
    finally:
        monkeypatch.undo()
        _reload_knowledge()


def test_file_mode_good_file_overrides(tmp_path, monkeypatch):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_GOOD_FILE_SCENARIO), encoding="utf-8")
    monkeypatch.setattr(settings, "scenario_file", str(good))
    try:
        mod = _reload_knowledge()
        assert mod.get_scenario().name == "文件想定"
        Scenario.model_validate(mod.get_scenario().model_dump())
    finally:
        monkeypatch.undo()
        _reload_knowledge()


# ============ 全局异常处理 ============


def test_unhandled_exception_shape(monkeypatch):
    """未捕获异常 → 统一 500 结构 {detail:{code,message}}，不泄内部栈。"""
    def boom() -> None:
        raise RuntimeError("boom-内部细节")

    monkeypatch.setattr(knowledge, "get_scenario", boom)
    resp = client_no_raise.get("/v1/operators/scenario")
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert detail["code"] == "internal_error"
    assert "boom" not in detail["message"]
