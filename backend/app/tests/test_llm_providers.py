# LLM provider 注册表测试：registry 完整性 / 未知 provider 回退 /
# token_plan / deepseek / bigmodel 构造（key 缺失 fail-fast / 双实例隔离）/
# 懒加载隔离 / get_llm_no_thinking 禁 thinking 变体（token_plan/deepseek
# 真禁思考、bigmodel 降格 enabled+low，均 bind 各自 bg 后台非流式实例；
# 其余 provider 原样直返）
import importlib
import sys

import pytest

import app.agent.llm as llm_reg
from app.core.config import settings

# 每个用例后清 lru_cache，防止 settings monkeypatch 被缓存定格
@pytest.fixture(autouse=True)
def _clear_cache():
    yield
    llm_reg.get_default_llm.cache_clear()


class _FakeLLM:
    """记录 bind 调用的假 LLM：bind 返回哨兵元组区分绑定前后对象。"""

    def __init__(self, bind_exc: Exception | None = None) -> None:
        self.bind_called = False
        self.bind_kwargs = None
        self._bind_exc = bind_exc

    def bind(self, **kwargs):
        self.bind_called = True
        if self._bind_exc is not None:
            raise self._bind_exc
        self.bind_kwargs = kwargs
        return ("BOUND", self)


def _import_tp_mod(monkeypatch):
    """导入 token_plan 模块（占位 key 防 key 缺失时模块级单例构造炸）。

    模块已缓存时占位 key 无副作用；未缓存且 key 为空时先占位再 import。
    """
    monkeypatch.setattr(settings, "token_plan_api_key", "sk-placeholder")
    return importlib.import_module("app.agent.llm.token_plan")


def _import_ds_mod(monkeypatch):
    """导入 deepseek 模块（占位 key 防御同 _import_tp_mod）。"""
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-placeholder")
    return importlib.import_module("app.agent.llm.deepseek")


def _import_bm_mod(monkeypatch):
    """导入 bigmodel 模块（占位 key 防御同 _import_tp_mod）。"""
    monkeypatch.setattr(settings, "bigmodel_api_key", "sk-placeholder")
    return importlib.import_module("app.agent.llm.bigmodel")


def test_registry_contains_all_providers():
    assert set(llm_reg.list_providers()) >= {
        "deepseek", "dashscope", "token_plan", "bigmodel",
    }


def test_unknown_provider_falls_back_to_deepseek(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "no_such_provider")
    llm = llm_reg.get_default_llm()
    # isinstance 而非类型名：provider 实例是 V3StreamSanitizerMixin 组合子类
    from langchain_deepseek import ChatDeepSeek

    assert isinstance(llm, ChatDeepSeek)


def test_token_plan_build_requires_api_key(monkeypatch):
    # 模块级 _build() 在首次 import 时执行：先给占位 key 让 import 可过
    # （模块已缓存时本步无副作用），再清空 key 验证 _build 的 fail-fast
    mod = _import_tp_mod(monkeypatch)
    monkeypatch.setattr(settings, "token_plan_api_key", "")
    with pytest.raises(RuntimeError, match="TOKEN_PLAN_API_KEY"):
        mod._build(stream_usage=True, tags=["main_agent"])


def test_token_plan_build_params(monkeypatch):
    monkeypatch.setattr(settings, "token_plan_api_key", "sk-test")
    monkeypatch.setattr(
        settings, "token_plan_base_url", "https://tp.example.com/compatible-mode/v1"
    )
    monkeypatch.setattr(settings, "token_plan_model_name", "qwen3.7-plus")
    mod = importlib.import_module("app.agent.llm.token_plan")
    llm = mod._build(stream_usage=True, tags=["main_agent"])
    # isinstance 而非类型名：provider 实例是 V3StreamSanitizerMixin 组合子类
    from langchain_openai import ChatOpenAI

    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == "qwen3.7-plus"
    assert llm.openai_api_base == "https://tp.example.com/compatible-mode/v1"
    # 工业级增强：显式超时与重试（其余 provider 未设，默认无限等待）
    assert llm.request_timeout == 120
    assert llm.max_retries == 6
    # 实例标签透传（SSE 事件层防线锚点）
    assert llm.tags == ["main_agent"]


def test_bg_llm_singleton_isolation(monkeypatch):
    """后台非流式单例防线锚点：tags=other_agent + stream_usage 关闭。

    防未来重构把双单例合并回共享实例（连接层串话面回归）。
    """
    mod = _import_tp_mod(monkeypatch)
    assert mod.token_plan_llm.tags == ["main_agent"]
    assert mod.token_plan_llm.stream_usage is True
    assert mod.token_plan_bg_llm.tags == ["other_agent"]
    assert mod.token_plan_bg_llm.stream_usage is False
    # 双实例必须相互独立（共享实例 = 共享 httpx 连接池，防线失效）
    assert mod.token_plan_llm is not mod.token_plan_bg_llm


def test_lazy_import_isolation(monkeypatch):
    """选中 deepseek 时不实例化 token_plan（key 缺失不炸无关 provider）。"""
    sys.modules.pop("app.agent.llm.token_plan", None)
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    llm_reg.get_default_llm()
    assert "app.agent.llm.token_plan" not in sys.modules


def test_no_thinking_token_plan_binds_disable(monkeypatch):
    """token_plan 下 bind extra_body 禁 thinking（基座=bg 后台实例），返回绑定对象非原单例。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "token_plan")
    tp_mod = _import_tp_mod(monkeypatch)
    monkeypatch.setattr(tp_mod, "token_plan_bg_llm", fake)
    bound = llm_reg.get_llm_no_thinking()
    assert bound == ("BOUND", fake)
    assert fake.bind_kwargs == {"extra_body": {"enable_thinking": False}}


def test_deepseek_build_requires_api_key(monkeypatch):
    # 模块级 _build() 在首次 import 时执行：先给占位 key 让 import 可过
    # （模块已缓存时本步无副作用），再清空 key 验证 _build 的 fail-fast
    mod = _import_ds_mod(monkeypatch)
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        mod._build(stream_usage=True, tags=["agent"])


def test_deepseek_build_params(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test")
    monkeypatch.setattr(settings, "deepseek_model_name", "deepseek-flash")
    mod = importlib.import_module("app.agent.llm.deepseek")
    llm = mod._build(stream_usage=True, tags=["agent"])
    # isinstance 而非类型名：provider 实例是 V3StreamSanitizerMixin 组合子类
    from langchain_deepseek import ChatDeepSeek

    assert isinstance(llm, ChatDeepSeek)
    assert llm.model_name == "deepseek-flash"
    # 工业级增强：显式超时（此前未设默认无限等待，对齐 token_plan 120s）
    assert llm.request_timeout == 120
    assert llm.max_retries == 6
    assert llm.tags == ["agent"]


def test_deepseek_bg_llm_isolation(monkeypatch):
    """deepseek 后台非流式单例防线锚点：tags=other_agent + stream_usage 关闭。

    防未来重构把双单例合并回共享实例（连接层串话面回归，镜像 token_plan 用例）。
    """
    mod = _import_ds_mod(monkeypatch)
    assert mod.deepseek_llm.tags == ["agent"]
    assert mod.deepseek_llm.stream_usage is True
    assert mod.deepseek_bg_llm.tags == ["other_agent"]
    assert mod.deepseek_bg_llm.stream_usage is False
    # 双实例必须相互独立（共享实例 = 共享 httpx 连接池，防线失效）
    assert mod.deepseek_llm is not mod.deepseek_bg_llm


def test_no_thinking_deepseek_binds_disable(monkeypatch):
    """deepseek 下 bind extra_body 禁 thinking（基座=bg 后台实例），返回绑定对象非原单例。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    ds_mod = _import_ds_mod(monkeypatch)
    monkeypatch.setattr(ds_mod, "deepseek_bg_llm", fake)
    bound = llm_reg.get_llm_no_thinking()
    assert bound == ("BOUND", fake)
    # DeepSeek 官方禁推理参数（api.deepseek.com + deepseek-flash 实测可用）
    assert fake.bind_kwargs == {"extra_body": {"thinking": {"type": "disabled"}}}


def test_no_thinking_deepseek_bind_failure_warns_and_falls_back(monkeypatch):
    """deepseek bind 抛异常仅 WARN 回退基础单例：禁思考是提速优化，不炸构建链。"""
    fake_bg = _FakeLLM(bind_exc=RuntimeError("bind boom"))
    fake_base = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    ds_mod = _import_ds_mod(monkeypatch)
    monkeypatch.setattr(ds_mod, "deepseek_bg_llm", fake_bg)
    monkeypatch.setattr(llm_reg, "get_llm", lambda: fake_base)
    assert llm_reg.get_llm_no_thinking() is fake_base


def test_no_thinking_other_provider_returns_base_untouched(monkeypatch):
    """无禁推理参数语义的 provider（dashscope）：原对象直返、bind 零调用（基础单例不动）。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "dashscope")
    monkeypatch.setattr(llm_reg, "get_llm", lambda: fake)
    assert llm_reg.get_llm_no_thinking() is fake
    assert fake.bind_called is False


def test_bigmodel_build_requires_api_key(monkeypatch):
    # 模块级 _build() 在首次 import 时执行：先给占位 key 让 import 可过
    # （模块已缓存时本步无副作用），再清空 key 验证 _build 的 fail-fast
    mod = _import_bm_mod(monkeypatch)
    monkeypatch.setattr(settings, "bigmodel_api_key", "")
    with pytest.raises(RuntimeError, match="BIGMODEL_API_KEY"):
        mod._build(stream_usage=True, tags=["main_agent"])


def test_bigmodel_build_params(monkeypatch):
    monkeypatch.setattr(settings, "bigmodel_api_key", "sk-test")
    monkeypatch.setattr(
        settings, "bigmodel_base_url", "https://open.bigmodel.cn/api/coding/paas/v4"
    )
    monkeypatch.setattr(settings, "bigmodel_model_name", "glm-5.3-flash")
    mod = importlib.import_module("app.agent.llm.bigmodel")
    llm = mod._build(stream_usage=True, tags=["main_agent"])
    # isinstance 而非类型名：provider 实例是 V3StreamSanitizerMixin 组合子类
    from langchain_openai import ChatOpenAI

    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == "glm-5.3-flash"
    assert llm.openai_api_base == "https://open.bigmodel.cn/api/coding/paas/v4"
    assert llm.request_timeout == 120
    assert llm.max_retries == 6
    assert llm.tags == ["main_agent"]


def test_bigmodel_bg_llm_isolation(monkeypatch):
    """bigmodel 后台非流式单例防线锚点：tags=other_agent + stream_usage 关闭。

    防未来重构把双单例合并回共享实例（连接层串话面回归，镜像 token_plan 用例）。
    """
    mod = _import_bm_mod(monkeypatch)
    assert mod.bigmodel_llm.tags == ["main_agent"]
    assert mod.bigmodel_llm.stream_usage is True
    assert mod.bigmodel_bg_llm.tags == ["other_agent"]
    assert mod.bigmodel_bg_llm.stream_usage is False
    # 双实例必须相互独立（共享实例 = 共享 httpx 连接池，防线失效）
    assert mod.bigmodel_llm is not mod.bigmodel_bg_llm


def test_no_thinking_bigmodel_binds_low_effort(monkeypatch):
    """bigmodel coding 端点无法禁思考（thinking 参数被 200 接受但忽略）：
    按「不能禁则最低强度」bind enabled+low（基座=bg 后台实例）。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "bigmodel")
    bm_mod = _import_bm_mod(monkeypatch)
    monkeypatch.setattr(bm_mod, "bigmodel_bg_llm", fake)
    bound = llm_reg.get_llm_no_thinking()
    assert bound == ("BOUND", fake)
    assert fake.bind_kwargs == {
        "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
    }


def test_no_thinking_bind_failure_warns_and_falls_back(monkeypatch):
    """bind 抛异常仅 WARN 回退基础单例：禁思考是提速优化，不炸构建链。"""
    fake_bg = _FakeLLM(bind_exc=RuntimeError("bind boom"))
    fake_base = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "token_plan")
    tp_mod = _import_tp_mod(monkeypatch)
    monkeypatch.setattr(tp_mod, "token_plan_bg_llm", fake_bg)
    monkeypatch.setattr(llm_reg, "get_llm", lambda: fake_base)
    assert llm_reg.get_llm_no_thinking() is fake_base


def test_no_thinking_provider_value_normalized(monkeypatch):
    """provider 值带空白/大写（如 env 写成 TOKEN_PLAN）归一后仍命中 bind。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "  TOKEN_PLAN  ")
    tp_mod = _import_tp_mod(monkeypatch)
    monkeypatch.setattr(tp_mod, "token_plan_bg_llm", fake)
    llm_reg.get_llm_no_thinking()
    assert fake.bind_called is True
