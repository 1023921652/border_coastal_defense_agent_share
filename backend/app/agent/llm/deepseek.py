from langchain_deepseek import ChatDeepSeek

from app.agent.llm.stream_compat import V3StreamSanitizerMixin
from app.core.config import settings


class _V3CompatChatDeepSeek(V3StreamSanitizerMixin, ChatDeepSeek):
    """组合 stream_compat 净化子类（同 token_plan.py，v2 无影响防 v3 隐患）。"""


# 命名规范：模块导出 {provider}_llm，registry 用 getattr(module, "deepseek_llm") 取实例
deepseek_llm = _V3CompatChatDeepSeek(
    model=settings.deepseek_model_name,
    temperature=settings.deepseek_temperature,
    tags=['agent'],
    # 流式 usage 统计：自定义 base_url 下不会默认开启（同 dashscope.py 注释），
    # 不开则流式响应不回传 usage_metadata，token 用量统计会全部漏计
    stream_usage=True,
    # timeout
    # 如果请求因网络超时、访问频率限制等问题失败时，系统重新发送该请求的最大尝试次数。重试采用带抖动的指数退避策略。网络错误、访问频率限制（429）以及服务端错误（5xx）会自动重试。401（未授权）、404 这类客户端错误不会进行重试。对于网络环境不稳定下的长时间运行智能代理任务，建议将该值调至 10‑15。
    max_retries = 6
)
