"""LLM 注册表：通过 LLM_PROVIDER 环境变量选择具体 provider。

新增 provider 步骤：
1. 在本目录新建 xxx.py，按需读 xxx 相关 env，暴露 `xxx_llm` 单例
2. 在 _REGISTRY 注册一个懒加载 lambda（避免未使用的 provider 也被实例化）

注意：lru_cache 保证 get_default_llm 进程级只构造一次。
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import Callable

from langchain_core.language_models import BaseChatModel

from app.core.config import settings

logger = logging.getLogger(__name__)

# provider 名 -> 构造函数（懒加载：未选中的 provider 不会被 import / 实例化）
_REGISTRY: dict[str, Callable[[], BaseChatModel]] = {
    "deepseek": lambda: _import_attr("app.agent.llm.deepseek", "deepseek_llm"),
    "dashscope": lambda: _import_attr("app.agent.llm.dashscope", "dashscope_llm"),
    "token_plan": lambda: _import_attr("app.agent.llm.token_plan", "token_plan_llm"),
    "bigmodel": lambda: _import_attr("app.agent.llm.bigmodel", "bigmodel_llm"),
}


def _import_attr(module: str, attr: str):
    """延迟 import；避免顶层一次性 import 所有 provider 触发不必要的副作用。"""
    import importlib

    return getattr(importlib.import_module(module), attr)


def list_providers() -> list[str]:
    """当前已注册的 provider 名列表（供调试 / Swagger 元信息用）。"""
    return list(_REGISTRY.keys())

# 新增 provider 流程（未来加 LLM 时）：
#   1. 在 app/agent/llm/ 新建 xxx.py，从 env 读配置并暴露 xxx_llm 单例
#   2. 在 __init__.py 的 _REGISTRY 加一行：
#   "xxx": lambda: _import_attr("app.agent.llm.xxx", "xxx_llm"),
#   3. 改 .env 的 LLM_PROVIDER=xxx 即切换
@lru_cache(maxsize=1)
def get_default_llm() -> BaseChatModel:
    """按 LLM_PROVIDER 环境变量返回对应 LLM 单例；进程级缓存。

    未知值回退到 'deepseek' 并告警，避免启动失败。
    """
    provider = settings.llm_provider.strip().lower()
    if provider not in _REGISTRY:
        logger.warning(
            "unknown LLM_PROVIDER=%r; available=%s; fallback to 'deepseek'",
            provider,
            list_providers(),
        )
        provider = "deepseek"
    logger.info("activating LLM provider: %s", provider)
    return _REGISTRY[provider]()


def register_provider(name: str, factory: Callable[[], BaseChatModel]) -> None:
    """运行期注册新 provider（供插件式扩展）。"""
    _REGISTRY[name.strip().lower()] = factory

def get_llm():
    """返回配置的 LLM 单例，用于 OpenWebUI task 请求的直 LLM 路径。

    具体使用哪个 provider 由 .env 的 LLM_PROVIDER 决定（默认 deepseek）。
    通过 Depends 注入便于测试替换；task 请求不走 agent、不写 checkpoint。
    """
    return get_default_llm()


# provider → (模块, 后台实例属性, bind extra_body)。extra_body 语义按端点实测裁定：
# - token_plan / deepseek：真禁思考（token_plan 实测 13.7s→1.5s；deepseek 是
#   官方 thinking disabled 参数，api.deepseek.com + deepseek-chat/flash 实测可用）
# - bigmodel：glm-5.3-flash coding 端点对 thinking 参数 200 接受但忽略（实测
#   disabled/enabled+low/裸调 reasoning_tokens 均 ~180），无法真正禁思考；按
#   「不能禁则最低强度」配 enabled+low——当前对端点无效但无害，端点日后支持
#   即自动生效为最低档
_NO_THINKING_BINDS: dict[str, tuple[str, str, dict]] = {
    "token_plan": (
        "app.agent.llm.token_plan",
        "token_plan_bg_llm",
        {"enable_thinking": False},
    ),
    "deepseek": (
        "app.agent.llm.deepseek",
        "deepseek_bg_llm",
        {"thinking": {"type": "disabled"}},
    ),
    "bigmodel": (
        "app.agent.llm.bigmodel",
        "bigmodel_bg_llm",
        {"thinking": {"type": "enabled"}, "reasoning_effort": "low"},
    ),
}


def get_llm_no_thinking():
    """禁 thinking 的后台 LLM 变体——业务调用点默认用它（子代理/RAG 工具/
    偏好总结/task 直连/调度变体；主控 get_llm() 保留 thinking 流式展示）。

    bind 基座是各 provider 的后台非流式独立实例（tags=["other_agent"]，
    与主链流式实例分离连接池）——token_plan 用 token_plan_bg_llm（自建
    网关并发流串话的连接层隔离防线），deepseek 官方用 deepseek_bg_llm，
    bigmodel 用 bigmodel_bg_llm。reasoning 模型（token_plan deepseek-v4 系
    / deepseek-flash）短结构化输出不需要长思考：token_plan 禁 thinking
    后单次调用实测 13.7s→1.5s；bigmodel coding 端点无法禁思考，降格配
    enabled+low（见 _NO_THINKING_BINDS 注释）。bind 产生新 Runnable 不改
    基础单例。dashscope 等无独立后台实例语义的 provider 原样返回基础
    单例。bind/import 失败仅 WARN 回退基础单例：禁思考与实例隔离是
    加固优化而非正确性依赖，构建链炸掉（maritime 降级无 AI 文案 /
    coa ⚠️）代价更高。
    """
    provider = settings.llm_provider.strip().lower()
    spec = _NO_THINKING_BINDS.get(provider)
    if spec is None:
        return get_llm()
    module_name, attr, extra_body = spec
    try:
        # 函数内延迟 import：与 registry 懒加载语义一致（未选中的 provider
        # 永不 import 对应模块，test_lazy_import_isolation 守护）
        import importlib

        base = getattr(importlib.import_module(module_name), attr)
        return base.bind(extra_body=extra_body)
    except Exception:
        logger.warning("[llm] 禁 thinking bind 失败，回退基础单例（慢但可用）", exc_info=True)
        return get_llm()