"""算子服务全局配置（pydantic-settings）。

env 变量统一加 OPERATOR_ 前缀，与 backend / 其他项目的同名配置互不干扰。
算子已确定性化（纯规则），无 LLM 配置项。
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

    # ============ 日志 ============
    log_level: str = "INFO"

    # ============ 想定/知识库数据源（knowledge.py）============
    # 非空则启动期从文件加载（.json/.yml/.yaml），pydantic 校验失败拒绝启动；
    # 空则用内置常量（app/knowledge.py 的 DEFAULT_*，单一真相源）
    scenario_file: str = ""
    knowledge_file: str = ""


settings = Settings()
