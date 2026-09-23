# LLM provider 注册表测试：registry 完整性 / 未知 provider 回退 /
# token_plan 构造与 key 缺失 fail-fast / 懒加载隔离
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
    assert llm.max_retries == 2


def test_lazy_import_isolation(monkeypatch):
    """选中 deepseek 时不实例化 token_plan（key 缺失不炸无关 provider）。"""
    sys.modules.pop("app.agent.llm.token_plan", None)
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    llm_reg.get_default_llm()
    assert "app.agent.llm.token_plan" not in sys.modules
