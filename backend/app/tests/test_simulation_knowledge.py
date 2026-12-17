"""想定/知识库真相源（app/c2/knowledge.py + GET 分发端点）测试——纯内存。

覆盖：
- 端点契约：免鉴权（无 token 200）、统一信封 {code, message, data}、
  data 直达真相源业务体（3.4.6/3.5.6，无 version 双层嵌套）
- c2 客户端：scenario GET 缓存命中 / knowledge 实时拉取（无缓存每次 GET）、
  GET 失败回退 app.c2.knowledge 本地兜底（永不抛）
- getter 深拷贝隔离：污染返回值不影响真相源与后续调用
- 常量模式：内置 DEFAULT_* 通过契约模型校验（漂移在 import 期即暴露）
- 文件模式 fail-fast：文件缺失 / 坏 JSON / 校验失败 → import 期 RuntimeError；
  合法 YAML 覆盖常量；结束后恢复默认（importlib.reload 同名空间，全局引用一致）
"""
from __future__ import annotations

import importlib
import json

import pytest
import yaml

from app.c2 import knowledge

pytestmark = pytest.mark.no_db_reset


# ============ 端点契约（免鉴权：无 token 200）============


async def test_endpoints_no_auth_envelope(async_client):
    r = await async_client.get("/api/v1/c2/scenario")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"code", "msg", "data"}
    assert body["code"] == 200
    assert body["msg"] == "success"
    # 模拟件与真实指控数据结构同步：多边形字段为三层 JSON 字符串
    # （"[[[lon,lat],...]]"），loads 剥集合层后与真相源两层格式一致
    data = body["data"]
    truth = knowledge.get_scenario()
    assert isinstance(data["border"], str)
    assert json.loads(data["border"]) == [truth["border"]]
    assert isinstance(data["assets"][0]["assetsCoordinates"], str)
    assert (
        json.loads(data["assets"][0]["assetsCoordinates"])
        == [truth["assets"][0]["assetsCoordinates"]]
    )
    assert isinstance(data["zones"][0]["zonesCoordinates"], str)
    assert (
        json.loads(data["zones"][0]["zonesCoordinates"])
        == [truth["zones"][0]["zonesCoordinates"]]
    )

    r = await async_client.get("/api/v1/c2/knowledge")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"code", "msg", "data"}
    assert body["code"] == 200
    assert body["data"] == knowledge.get_knowledge()


# ============ c2 客户端（GET 缓存 / 失败回退）============


class _FakeResp:
    status_code = 200

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        # 模拟真实指控信封响应（信封码 200，见 _unwrap_envelope 校验；
        # data 直达业务体，3.4.6/3.5.6 单层）
        return {
            "code": 200,
            "message": "success",
            "data": {"name": "来自指控平台的想定"},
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


async def test_c2_scenario_polygon_str_parsed(monkeypatch):
    """真实指控三层字符串多边形入口解析：border/assetsCoordinates/
    zonesCoordinates str → loads 剥集合层成两层 list，与本地真相源同构。"""
    from app.c2 import client as c2

    def _wrap(poly) -> str:  # 两层 list → 三层 JSON 字符串（真实指控格式）
        return json.dumps([poly])

    truth = knowledge.get_scenario()
    data = {
        **truth,
        "border": _wrap(truth["border"]),
        "assets": [
            {**a, "assetsCoordinates": _wrap(a["assetsCoordinates"])}
            for a in truth["assets"]
        ],
        "zones": [
            {**z, "zonesCoordinates": _wrap(z["zonesCoordinates"])}
            for z in truth["zones"]
        ],
    }

    class _Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"code": 200, "message": "success", "data": data}

    class _Client:
        async def get(self, url: str) -> "_Resp":
            return _Resp()

    async def _fake_client() -> _Client:
        return _Client()

    monkeypatch.setattr(c2, "_scenario_cache", None)
    monkeypatch.setattr(c2, "get_c2_client", _fake_client)

    assert await c2.aget_scenario() == truth


async def test_c2_scenario_polygon_null_normalized(monkeypatch):
    """真实指控多边形字段 null 归一：显式 null / 字符串 "null" → []；
    缺键 item 不被补键（保留「指控端未声明该字段」语义）。"""
    from app.c2 import client as c2

    class _Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {
                "code": 200,
                "message": "success",
                "data": {
                    "name": "null 想定",
                    "border": None,
                    "assets": [{"name": "x", "assetsCoordinates": None}],
                    "zones": [
                        {"name": "y", "zonesCoordinates": "null"},  # 字符串 null 同覆盖
                        {"name": "z"},  # 缺键不补
                    ],
                },
            }

    class _Client:
        async def get(self, url: str) -> "_Resp":
            return _Resp()

    async def _fake_client() -> _Client:
        return _Client()

    monkeypatch.setattr(c2, "_scenario_cache", None)
    monkeypatch.setattr(c2, "get_c2_client", _fake_client)

    got = await c2.aget_scenario()
    assert got["border"] == []
    assert got["assets"][0]["assetsCoordinates"] == []
    assert got["zones"][0]["zonesCoordinates"] == []
    assert "zonesCoordinates" not in got["zones"][1]


async def test_c2_scenario_polygon_bad_str_falls_back(monkeypatch):
    """多边形字段乱串（JSONDecodeError ⊂ ValueError）→ 既有 except 兜底
    回退本地真相源，永不抛。"""
    from app.c2 import client as c2

    class _Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {
                "code": 200,
                "message": "success",
                "data": {"name": "坏想定", "border": "不是合法JSON[[["},
            }

    class _Client:
        async def get(self, url: str) -> "_Resp":
            return _Resp()

    async def _fake_client() -> _Client:
        return _Client()

    monkeypatch.setattr(c2, "_scenario_cache", None)
    monkeypatch.setattr(c2, "get_c2_client", _fake_client)

    assert await c2.aget_scenario() == knowledge.get_scenario()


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
    p.write_text("name: 单测坏想定\nassets: 1\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="校验失败"):
        _reload_with_files(monkeypatch, scenario_file=str(p))
    _reload_with_files(monkeypatch)


def test_file_mode_valid_yaml_overrides(monkeypatch, tmp_path):
    p = tmp_path / "scenario.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "name": "单测自定义想定",
                "enemySide": "south",
                "border": [[121.0, 31.0], [122.0, 31.5]],
                "assets": [
                    {
                        "name": "测试要地",
                        "assetsCoordinates": [
                            [121.0, 31.0], [121.1, 31.0], [121.05, 31.1],
                        ],
                        "importance": 0.5,
                    }
                ],
                "zones": [
                    {
                        "name": "测试警戒区",
                        "kind": "alert",
                        "zonesCoordinates": [
                            [121.0, 31.0], [121.2, 31.0], [121.1, 31.2],
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    try:
        _reload_with_files(monkeypatch, scenario_file=str(p))
        assert knowledge.get_scenario()["name"] == "单测自定义想定"
        assert knowledge.get_scenario()["enemySide"] == "south"
        assert knowledge.get_scenario()["assets"][0]["name"] == "测试要地"
        assert knowledge.get_scenario()["zones"][0]["kind"] == "alert"
    finally:
        _reload_with_files(monkeypatch)
    assert knowledge.get_scenario()["name"] == knowledge.DEFAULT_SCENARIO["name"]
