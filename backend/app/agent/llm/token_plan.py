from langchain_openai import ChatOpenAI

from app.core.config import settings

# 命名规范与 deepseek.py / dashscope.py 一致：模块导出 {provider}_llm，
# registry 用 getattr(module, "token_plan_llm") 取实例


def _build() -> ChatOpenAI:
    if not settings.token_plan_api_key:
        # 注册表懒加载保证：只有 LLM_PROVIDER=token_plan 时才会走到这里，
        # key 缺失在启动期抛清晰中文错误，优于运行期远端 401 的模糊表现
        raise RuntimeError(
            "LLM_PROVIDER=token_plan 但未配置 TOKEN_PLAN_API_KEY（.env）"
        )
    return ChatOpenAI(
        api_key=settings.token_plan_api_key,
        base_url=settings.token_plan_base_url,
        model=settings.token_plan_model_name,
        temperature=settings.token_plan_temperature,
        # 流式 usage 统计：自定义 base_url 下不会默认开启（同 dashscope.py 注释）
        stream_usage=True,
        timeout=120,  # 单次请求墙上时钟上限（默认无限等待，agent 链路不可接受）
        max_retries=6,  # 网络抖动重试（openai client 默认即 2，显式声明）
        tags=["main_agent"],
        # timeout
        # 如果请求因网络超时、访问频率限制等问题失败时，系统重新发送该请求的最大尝试次数。重试采用带抖动的指数退避策略。网络错误、访问频率限制（429）以及服务端错误（5xx）会自动重试。401（未授权）、404 这类客户端错误不会进行重试。对于网络环境不稳定下的长时间运行智能代理任务，建议将该值调至 10‑15。
        # max_retries
    )


token_plan_llm = _build()
