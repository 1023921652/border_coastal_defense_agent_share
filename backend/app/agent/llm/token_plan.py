from langchain_openai import ChatOpenAI

from app.agent.llm.stream_compat import V3StreamSanitizerMixin
from app.core.config import settings

# 命名规范与 deepseek.py / dashscope.py 一致：模块导出 {provider}_llm，
# registry 用 getattr(module, "token_plan_llm") 取实例


class _V3CompatChatOpenAI(V3StreamSanitizerMixin, ChatOpenAI):
    """组合 stream_compat 净化子类（剔流式 tool_call chunk 空串
    name/id）——v2 路径无影响，防 astream_events 切 v3 后空串覆盖
    sticky name 触发 ToolNode 死循环（见 stream_compat.py 模块注释）。"""


def _build(*, stream_usage: bool, tags: list[str]) -> ChatOpenAI:
    if not settings.token_plan_api_key:
        # 注册表懒加载保证：只有 LLM_PROVIDER=token_plan 时才会走到这里，
        # key 缺失在启动期抛清晰中文错误，优于运行期远端 401 的模糊表现
        raise RuntimeError(
            "LLM_PROVIDER=token_plan 但未配置 TOKEN_PLAN_API_KEY（.env）"
        )
    return _V3CompatChatOpenAI(
        api_key=settings.token_plan_api_key,
        base_url=settings.token_plan_base_url,
        model=settings.token_plan_model_name,
        temperature=settings.token_plan_temperature,
        # 流式 usage 统计：自定义 base_url 下不会默认开启（同 dashscope.py
        # 注释）；仅对流式请求有意义，非流式实例传 False
        stream_usage=stream_usage,
        timeout=120,  # 单次请求墙上时钟上限（默认无限等待，agent 链路不可接受）
        max_retries=6,  # 网络抖动重试（openai client 默认即 2，显式声明）
        # timeout
        # 如果请求因网络超时、访问频率限制等问题失败时，系统重新发送该请求的最大尝试次数。重试采用带抖动的指数退避策略。网络错误、访问频率限制（429）以及服务端错误（5xx）会自动重试。401（未授权）、404 这类客户端错误不会进行重试。对于网络环境不稳定下的长时间运行智能代理任务，建议将该值调至 10‑15。
        # max_retries
        tags=tags,
    )


# 主链实例：值班员对话 agent 专用（registry → get_llm()）——流式 +
# thinking 展示 + stream_usage token 统计
token_plan_llm = _build(stream_usage=True, tags=["main_agent"])

# 后台非流式实例：get_llm_no_thinking() 的 bind 基座（偏好总结/全部
# 子代理/RAG 工具/voice/task 直连/调度变体）。独立 ChatOpenAI 实例 =
# 独立 openai client/httpx 连接池——与主链流式在网关/连接层彻底隔离
# （自建网关并发流串话防线，LangChain callbacks 管不到 HTTP 层）；
# tags=["other_agent"] 供 chat/service.py astream_events 事件层硬防线识别
token_plan_bg_llm = _build(stream_usage=False, tags=["other_agent"])
