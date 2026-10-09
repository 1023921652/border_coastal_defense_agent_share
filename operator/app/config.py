"""算子服务全局配置（pydantic-settings）。

env 变量统一加 OPERATOR_ 前缀，与 backend / 其他项目的同名配置互不干扰。
"""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPERATOR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ============ LLM（OpenAI 兼容端点） ============
    llm_api_key: str = ""
    llm_base_url: str = (
        "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )
    llm_model: str = "deepseek-v4-flash-0731"
    llm_temperature: float = 0.0
    # 单次调用超时：1Hz 解算节奏下从严控制（backend 侧还有外层墙钟兜底）
    llm_timeout_sec: float = 25.0
    # 注意：混合推理模型的思考 tokens 计入 completion，1024 会被思考耗尽致 content 为空
    llm_max_tokens: int = 4096

    # ============ 日志 ============
    log_level: str = "INFO"


settings = Settings()
