"""用户偏好学习域：per-user markdown 档案存储。

消费方：
- app/agent/middleware/preference_injection.py（读 + 注入 SystemMessage）
- app/agent/middleware/preference_summarization.py（水位触发后台总结 + 覆写）
"""
from app.agent.user_preferences.store import (
    PreferenceStore,
    get_preference_store,
)

__all__ = ["PreferenceStore", "get_preference_store"]
