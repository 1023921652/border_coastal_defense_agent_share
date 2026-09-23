"""Settings 加载与校验测试。

覆盖三个关键点：
- `KNOWN_MODELS` CSV 字符串解析
- prod 环境 + 默认 jwt_secret 应启动失败
- 非法 int 值应启动失败（pydantic 严格校验）
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError


def _build_settings(**env_overrides):
    """用临时 env 构造一个新 Settings 实例（不影响全局单例）。

    pydantic-settings 读取的是 os.environ 快照，因此用 monkeypatch 比 setdefault 更稳。
    """
    from app.core.config import Settings

    return Settings(_env_override=env_overrides)  # type: ignore[arg-type]


def test_known_models_csv_parse(monkeypatch):
    """`KNOWN_MODELS=a, b ,c` → ["a", "b", "c"]（空白被 strip、空段被丢弃）。"""
    from app.core.config import Settings

    monkeypatch.setenv("KNOWN_MODELS", "a, b ,c")
    s = Settings()
    assert s.known_models == ["a", "b", "c"]


def test_prod_env_rejects_default_jwt_secret(monkeypatch):
    """env=prod + jwt_secret=默认占位 → 启动期 ValidationError。"""
    from app.core.config import Settings

    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("JWT_SECRET", "change-me-in-prod")
    with pytest.raises(ValidationError):
        Settings()


def test_prod_env_accepts_custom_jwt_secret(monkeypatch):
    """env=prod + 自定义 jwt_secret → 通过。"""
    from app.core.config import Settings

    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("JWT_SECRET", "a-very-strong-secret")
    s = Settings()
    assert s.env == "prod"
    assert s.jwt_secret == "a-very-strong-secret"


def test_non_int_rejected(monkeypatch):
    """`EMBEDDING_VECTOR_DIM=abc` → ValidationError（而非静默回退默认值）。"""
    from app.core.config import Settings

    monkeypatch.setenv("EMBEDDING_VECTOR_DIM", "abc")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_singleton_loads_successfully():
    """全局单例加载成功（smoke：保证字段无遗漏、类型无误）。"""
    from app.core.config import settings

    assert isinstance(settings.known_models, list)
    assert settings.embedding_vector_dim > 0
    assert settings.rate_limit_ingest_per_min > 0
