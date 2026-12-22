from langchain_deepseek import ChatDeepSeek

from app.agent.llm.stream_compat import V3StreamSanitizerMixin
from app.core.config import settings


class _V3CompatChatDeepSeek(V3StreamSanitizerMixin, ChatDeepSeek):
    """组合 stream_compat 净化子类（同 token_plan.py，v2 无影响防 v3 隐患）。"""


def _build(*, stream_usage: bool, tags: list[str]) -> ChatDeepSeek:
    if not settings.deepseek_api_key:
        # 注册表懒加载保证：只有 LLM_PROVIDER=deepseek 时才会走到这里，
        # key 缺失在启动期抛清晰中文错误，优于运行期远端 401 的模糊表现
        # （同 token_plan.py 范式）
        raise RuntimeError(
            "LLM_PROVIDER=deepseek 但未配置 DEEPSEEK_API_KEY（.env）"
        )
    return _V3CompatChatDeepSeek(
        model=settings.deepseek_model_name,
        temperature=settings.deepseek_temperature,
        api_key=settings.deepseek_api_key,
        tags=tags,
        # 流式 usage 统计：官方端点下不默认开启（同 dashscope.py 注释），
        # 不开则流式响应不回传 usage_metadata，token 用量统计会全部漏计；
        # 仅对流式请求有意义，非流式实例传 False
        stream_usage=stream_usage,
        timeout=120,  # 单次请求墙上时钟上限（默认无限等待，agent 链路不可接受）
        # timeout
        # 如果请求因网络超时、访问频率限制等问题失败时，系统重新发送该请求的最大尝试次数。重试采用带抖动的指数退避策略。网络错误、访问频率限制（429）以及服务端错误（5xx）会自动重试。401（未授权）、404 这类客户端错误不会进行重试。对于网络环境不稳定下的长时间运行智能代理任务，建议将该值调至 10‑15。
        max_retries=6,
    )


# 命名规范：模块导出 {provider}_llm，registry 用 getattr(module, "deepseek_llm") 取实例

# 主链实例：值班员对话 agent 专用（registry → get_llm()）——流式 +
# stream_usage token 统计（thinking 展示由主链协议自然承载）
deepseek_llm = _build(stream_usage=True, tags=["agent"])

# 后台非流式实例：get_llm_no_thinking() 的 bind 基座（偏好总结/全部
# 子代理/RAG 工具/voice/task 直连/调度变体）。独立 ChatDeepSeek 实例 =
# 独立 openai client/httpx 连接池——与主链流式在连接层彻底隔离（镜像
# token_plan_bg_llm 范式）；tags=["other_agent"] 供 chat/service.py
# astream_events 事件层硬防线识别（后台调用的 token 永进不了值班员 SSE 流）
deepseek_bg_llm = _build(stream_usage=False, tags=["other_agent"])
