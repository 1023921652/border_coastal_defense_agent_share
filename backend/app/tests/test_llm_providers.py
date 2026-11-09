# LLM provider 注册表测试：registry 完整性 / 未知 provider 回退 /
# token_plan 构造与 key 缺失 fail-fast / 懒加载隔离 /
# get_llm_no_thinking 禁 thinking 变体四态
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


def test_registry_contains_all_providers():
    assert set(llm_reg.list_providers()) >= {"deepseek", "dashscope", "token_plan"}


def test_unknown_provider_falls_back_to_deepseek(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "no_such_provider")
    llm = llm_reg.get_default_llm()
    assert type(llm).__name__ == "ChatDeepSeek"


def test_token_plan_build_requires_api_key(monkeypatch):
    # 模块级 _build() 在首次 import 时执行：先给占位 key 让 import 可过
    # （模块已缓存时本步无副作用），再清空 key 验证 _build 的 fail-fast
    monkeypatch.setattr(settings, "token_plan_api_key", "sk-placeholder")
    mod = importlib.import_module("app.agent.llm.token_plan")
    monkeypatch.setattr(settings, "token_plan_api_key", "")
    with pytest.raises(RuntimeError, match="TOKEN_PLAN_API_KEY"):
        mod._build()


def test_token_plan_build_params(monkeypatch):
    monkeypatch.setattr(settings, "token_plan_api_key", "sk-test")
    monkeypatch.setattr(
        settings, "token_plan_base_url", "https://tp.example.com/compatible-mode/v1"
    )
    monkeypatch.setattr(settings, "token_plan_model_name", "qwen3.7-plus")
    mod = importlib.import_module("app.agent.llm.token_plan")
    llm = mod._build()
    assert type(llm).__name__ == "ChatOpenAI"
    assert llm.model_name == "qwen3.7-plus"
    assert llm.openai_api_base == "https://tp.example.com/compatible-mode/v1"
    # 工业级增强：显式超时与重试（其余 provider 未设，默认无限等待）
    assert llm.request_timeout == 120
    assert llm.max_retries == 6


def test_lazy_import_isolation(monkeypatch):
    """选中 deepseek 时不实例化 token_plan（key 缺失不炸无关 provider）。"""
    sys.modules.pop("app.agent.llm.token_plan", None)
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    llm_reg.get_default_llm()
    assert "app.agent.llm.token_plan" not in sys.modules


def test_no_thinking_token_plan_binds_disable(monkeypatch):
    """token_plan 下 bind extra_body 禁 thinking，返回绑定对象非原单例。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "token_plan")
    monkeypatch.setattr(llm_reg, "get_llm", lambda: fake)
    bound = llm_reg.get_llm_no_thinking()
    assert bound == ("BOUND", fake)
    assert fake.bind_kwargs == {"extra_body": {"enable_thinking": False}}


def test_no_thinking_other_provider_returns_base_untouched(monkeypatch):
    """非 token_plan 无此参数语义：原对象直返、bind 零调用（基础单例不动）。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(llm_reg, "get_llm", lambda: fake)
    assert llm_reg.get_llm_no_thinking() is fake
    assert fake.bind_called is False


def test_no_thinking_bind_failure_warns_and_falls_back(monkeypatch):
    """bind 抛异常仅 WARN 回退基础单例：禁思考是提速优化，不炸构建链。"""
    fake = _FakeLLM(bind_exc=RuntimeError("bind boom"))
    monkeypatch.setattr(settings, "llm_provider", "token_plan")
    monkeypatch.setattr(llm_reg, "get_llm", lambda: fake)
    assert llm_reg.get_llm_no_thinking() is fake


def test_no_thinking_provider_value_normalized(monkeypatch):
    """provider 值带空白/大写（如 env 写成 TOKEN_PLAN）归一后仍命中 bind。"""
    fake = _FakeLLM()
    monkeypatch.setattr(settings, "llm_provider", "  TOKEN_PLAN  ")
    monkeypatch.setattr(llm_reg, "get_llm", lambda: fake)
    llm_reg.get_llm_no_thinking()
    assert fake.bind_called is True
