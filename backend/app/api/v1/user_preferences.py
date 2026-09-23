"""用户偏好档案 REST：GET / PUT `/v1/user-preferences`。

供前端「用户空间 → 用户偏好」tab 展示 / 编辑 / 应用。与 auth.py 的
`/v1/auth/me/preferences`（UI 主题偏好，DB 存储）是两个独立体系，故
独立前缀防混淆。

语义约定：
- GET：读 per-user md 档案。读失败 store 内部已吞返 ""（偏好是增强
  非依赖），端点恒 200；max_chars 随响应下发（前端 maxlength 单一来源）
- PUT：用户手动编辑后「应用」→ asave 全量覆写 + 写穿缓存，下一次
  model call 的 SystemMessage 注入即拿到用户版档案（天然即时生效）。
  编辑期间后台自动总结可能覆写 md——PUT 后写赢（手动优先），页面明示
- 并发：多 pod 文件覆写竞态 = 后写赢（与后台总结一致，幂等可接受）
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from app.agent.user_preferences.schemas import PreferenceOut, PreferenceUpdateIn
from app.agent.user_preferences.store import get_preference_store
from app.auth.deps import CurrentUser
from app.core.config import settings
from app.core.rate_limit import limiter

logger = logging.getLogger("user_preferences")

router = APIRouter(prefix="/v1/user-preferences", tags=["user-preferences"])

_RATE_GET = f"{settings.rate_limit_pref_get_per_min}/minute"
_RATE_PUT = f"{settings.rate_limit_pref_put_per_min}/minute"


def _max_chars() -> int:
    """上限 clamp：与中间件落盘截断同源（单一上限来源）。"""
    return max(100, min(8000, int(settings.user_prefs_max_chars)))


@router.get("", response_model=PreferenceOut)
@limiter.limit(_RATE_GET)
async def get_preference_profile(request: Request, ctx: CurrentUser) -> PreferenceOut:
    """读当前用户偏好档案；无档案返 content="" + updated_at=None。"""
    store = get_preference_store()
    content = await store.aload(ctx.tenant_id, ctx.user_id)
    updated_at = await store.amtime(ctx.tenant_id, ctx.user_id)
    return PreferenceOut(
        content=content,
        updated_at=updated_at,
        max_chars=_max_chars(),
    )


@router.put("", response_model=PreferenceOut)
@limiter.limit(_RATE_PUT)
async def put_preference_profile(
    request: Request, ctx: CurrentUser, body: PreferenceUpdateIn
) -> PreferenceOut:
    """手动编辑应用：全量覆写档案（写穿缓存 → 下一次 model call 即生效）。

    空串 = 清空偏好（注入中间件遇空白跳过注入）。超限 413 在写盘前
    拦截，旧档案保持不动。
    """
    store = get_preference_store()
    limit = _max_chars()
    if len(body.content) > limit:
        raise HTTPException(
            status_code=413,
            detail={
                "code": "content_too_large",
                "message": f"偏好档案超过 {limit} 字符上限（当前 {len(body.content)}）",
            },
        )
    try:
        await store.asave(ctx.tenant_id, ctx.user_id, body.content)
    except OSError:
        logger.warning(
            "[user-prefs] manual save failed eid=%s uid=%s",
            ctx.tenant_id, ctx.user_id, exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail={"code": "persist_failed", "message": "偏好保存失败，请稍后重试"},
        )
    return PreferenceOut(
        content=body.content,
        updated_at=await store.amtime(ctx.tenant_id, ctx.user_id),
        max_chars=limit,
    )
