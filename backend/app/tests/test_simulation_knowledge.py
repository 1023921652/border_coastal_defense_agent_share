"""想定/知识库真相源（app/c2/knowledge.py + GET 分发端点）测试——纯内存。

覆盖：
- 端点契约：免鉴权（无 token 200）、统一信封 {code, message, data}、
  data 内为 {version, data:真相源}
- c2 客户端：scenario GET 缓存命中 / knowledge 实时拉取（无缓存每次 GET）、
  GET 失败回退 app.c2.knowledge 本地兜底（永不抛）
- getter 深拷贝隔离：污染返回值不影响真相源与后续调用
- 常量模式：内置 DEFAULT_* 通过契约模型校验（漂移在 import 期即暴露）
- 文件模式 fail-fast：文件缺失 / 坏 JSON / 校验失败 → import 期 RuntimeError；
  合法 YAML 覆盖常量；结束后恢复默认（importlib.reload 同名空间，全局引用一致）
"""
from __future__ import annotations

import importlib

import pytest
import yaml

from app.c2 import knowledge

pytestmark = pytest.mark.no_db_reset


# ============ 端点契约（免鉴权：无 token 200）============


async def test_endpoints_no_auth_envelope(async_client):
    r = await async_client.get("/api/v1/c2/scenario")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 0
    assert body["message"] == "success"
    assert body["data"] == {
        "version": knowledge.SCENARIO_VERSION,
        "data": knowledge.get_scenario(),
    }

    r = await async_client.get("/api/v1/c2/knowledge")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 0
    assert body["data"] == {
        "version": knowledge.KNOWLEDGE_VERSION,
        "data": knowledge.get_knowledge(),
    }


async def test_tactics_endpoint_no_auth_envelope(async_client):
    """战术库独立分发端点（coa_agent 战术关联真相源，免鉴权统一信封）。"""
    r = await async_client.get("/api/v1/c2/tactics")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 0
    assert body["data"] == {
        "version": knowledge.TACTICS_VERSION,
        "data": knowledge.get_tactics(),
    }
    tactics = body["data"]["data"]
    ids = [t["tactic_id"] for t in tactics]
    # tactic_id 唯一且有序（稳定 id：历史落库数据引用不随增删漂移）
    assert len(ids) == len(set(ids)) and ids == sorted(ids)
    assert all(t.get("title") and t.get("detail") for t in tactics)


async def test_tactics_isolated_from_knowledge():
    """tactics 刻意不并入 get_knowledge()：知识库字典随请求直传 operator
    generate_defense_plan（extra=forbid），混入会被算子 422 拒绝；
    get_tactics 返回深拷贝（污染不影响真相源）。"""
    assert "tactics" not in knowledge.get_knowledge()
    t = knowledge.get_tactics()
    t[0]["tactic_id"] = "污染"
    assert knowledge.get_tactics()[0]["tactic_id"] != "污染"


# ============ c2 客户端（GET 缓存 / 失败回退）============


class _FakeResp:
    status_code = 200

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        # 模拟 /api/v1/c2 信封响应（data 内为 {version, data} 原业务体）
        return {
            "code": 0,
            "message": "success",
            "data": {"version": "v", "data": {"name": "来自指控平台的想定"}},
        }


class _FakeC2Client:
    def __init__(self) -> None:
        self.get_calls = 0

    async def get(self, url: str) -> "_FakeResp":
        self.get_calls += 1
        return _FakeResp()


async def test_c2_aget_success_caches(monkeypatch):
    """scenario GET 成功后缓存：二次调用不再发请求，且返回深拷贝。"""
    from app.c2 import client as c2

    fake = _FakeC2Client()

    async def _fake_client() -> _FakeC2Client:
        return fake

    monkeypatch.setattr(c2, "_scenario_cache", None)
    monkeypatch.setattr(c2, "get_c2_client", _fake_client)

    d1 = await c2.aget_scenario()
    assert d1 == {"name": "来自指控平台的想定"}
    assert await c2.aget_scenario() == d1
    assert fake.get_calls == 1  # 缓存命中，GET 只发一次
    d1["name"] = "污染"
    assert (await c2.aget_scenario())["name"] == "来自指控平台的想定"  # 深拷贝


async def test_c2_aget_knowledge_no_cache_realtime(monkeypatch):
    """knowledge 实时拉取（无缓存）：每次 GET 都发请求，返回值修改不影响下次。"""
    from app.c2 import client as c2

    fake = _FakeC2Client()

    async def _fake_client() -> _FakeC2Client:
        return fake

    monkeypatch.setattr(c2, "get_c2_client", _fake_client)

    d1 = await c2.aget_knowledge()
    d2 = await c2.aget_knowledge()
    assert d1 == {"name": "来自指控平台的想定"}
    assert d2 == {"name": "来自指控平台的想定"}
    assert fake.get_calls == 2  # 无缓存，每次都发 GET
    d1["name"] = "污染"
    assert (await c2.aget_knowledge())["name"] == "来自指控平台的想定"


async def test_c2_aget_failure_falls_back_local(monkeypatch):
    """GET 失败回退 app.c2.knowledge 本地兜底（永不抛，数据一致）。"""
    from app.c2 import client as c2

    async def _boom():
        raise RuntimeError("no http in tests")

    monkeypatch.setattr(c2, "_scenario_cache", None)
    monkeypatch.setattr(c2, "get_c2_client", _boom)

    assert await c2.aget_scenario() == knowledge.get_scenario()
    assert await c2.aget_knowledge() == knowledge.get_knowledge()


# ============ getter 深拷贝隔离 ============


async def test_getter_deepcopy_isolation():
    s1 = knowledge.get_scenario()
    s1["assets"][0]["name"] = "被污染的名称"
    s1["zones"].append({"name": "假区域"})

    s2 = knowledge.get_scenario()
    assert s2["assets"][0]["name"] == knowledge.DEFAULT_SCENARIO["assets"][0]["name"]
    assert len(s2["zones"]) == len(knowledge.DEFAULT_SCENARIO["zones"])

    # 知识库同理
    k1 = knowledge.get_knowledge()
    k1["units"].clear()
    assert len(knowledge.get_knowledge()["units"]) == len(
        knowledge.DEFAULT_DEFENSE_KNOWLEDGE["units"]
    )


def test_builtin_constants_pass_contract():
    """常量模式定稿：内置数据与契约模型校验结果一致（防手改漂移）。"""
    assert knowledge.get_scenario() == (
        knowledge.Scenario.model_validate(knowledge.DEFAULT_SCENARIO).model_dump()
    )
    assert knowledge.get_knowledge() == (
        knowledge.DefenseKnowledge.model_validate(
            knowledge.DEFAULT_DEFENSE_KNOWLEDGE
        ).model_dump()
    )


# ============ 文件模式（importlib.reload，finally 恢复默认）============


def _reload_with_files(monkeypatch, scenario_file: str = "", knowledge_file: str = ""):
    """以指定覆盖文件重载 knowledge 模块；用法上调用方须在结束后再调
    ``_reload_with_files(monkeypatch)`` 恢复默认（conftest/其他模块持有的
    函数引用共享同名空间，恢复后全局一致）。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "simulation_scenario_file", scenario_file)
    monkeypatch.setattr(settings, "simulation_knowledge_file", knowledge_file)
    return importlib.reload(knowledge)


def test_file_mode_missing_file_fail_fast(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError, match="不存在"):
        _reload_with_files(monkeypatch, scenario_file=str(tmp_path / "absent.yaml"))
    _reload_with_files(monkeypatch)


def test_file_mode_bad_json_fail_fast(monkeypatch, tmp_path):
    p = tmp_path / "scenario.json"
    p.write_text("{ not valid json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="解析失败"):
        _reload_with_files(monkeypatch, scenario_file=str(p))
    _reload_with_files(monkeypatch)


def test_file_mode_validation_fail_fast(monkeypatch, tmp_path):
    p = tmp_path / "scenario.yaml"
    p.write_text("center: [0, 0]\nassets: 1\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="校验失败"):
        _reload_with_files(monkeypatch, scenario_file=str(p))
    _reload_with_files(monkeypatch)


def test_file_mode_valid_yaml_overrides(monkeypatch, tmp_path):
    p = tmp_path / "scenario.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "name": "单测自定义想定",
                "center": [0.0, 0.0],
                "assets": [
                    {
                        "name": "测试要地", "x": 1.0, "y": 2.0,
                        "importance": 0.5, "alert_radius": 5.0,
                    }
                ],
                "border": [[0.0, 0.0], [10.0, 10.0]],
            }
        ),
        encoding="utf-8",
    )
    try:
        _reload_with_files(monkeypatch, scenario_file=str(p))
        assert knowledge.get_scenario()["name"] == "单测自定义想定"
        assert knowledge.get_scenario()["assets"][0]["name"] == "测试要地"
    finally:
        _reload_with_files(monkeypatch)
    assert knowledge.get_scenario()["name"] == knowledge.DEFAULT_SCENARIO["name"]
