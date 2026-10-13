"""态势卡片 async SQL DAO（无业务逻辑）。

风格参照 app/notifications/repository.py：SQL 错误抛原异常由 caller
决策（assembly 侧 WARN 不阻断推卡 / service 侧转 ⚠️ 文案）。

关键函数：
- new_situation_id：16 位大写 hex 业务键
- save_card：推卡落库（enterprise_id 取 contextvar，后台 task 回退系统租户）
- get_card_by_uuid：按态势 id 取全量卡片（跨租户返 None 不抛，防存在性泄露）
- update_coa：方案回填（同 situation_id 后写赢；不存在的行静默 0 行）
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime

from sqlalchemy import select, update

from app.core.config import settings
from app.core.tenant import get_current_tenant_id
from app.core.time import now_bj_naive
from app.db.mysql.session import async_session_factory
from app.situation.models import SituationCardRecord

logger = logging.getLogger(__name__)

_HEADLINE_MAX = 128


def new_situation_id() -> str:
    """16 位大写 hex 态势 id：无冒号（thread_id 文件名兼容）、展示友好、
    unique 索引兜底（截断 64bit 碰撞概率可忽略）。"""
    return uuid.uuid4().hex[:16].upper()


def _resolve_eid() -> int:
    """落库企业归属：优先请求上下文（HTTP 链路），后台 task 回退系统租户。"""
    return get_current_tenant_id() or settings.tracks_system_tenant_id


async def save_card(card: dict) -> None:
    """推卡落库（INSERT）。失败抛 SQLAlchemyError 由 caller 决策——
    assembly 侧仅 WARN，绝不阻断推卡主链路。"""
    sid = card.get("situation_id") or ""
    if not sid:
        raise ValueError("card 缺少 situation_id（应由 assemble_and_publish 注入）")

    generated_at = card.get("generated_at")
    if isinstance(generated_at, str):
        try:
            # ISO aware（now_bj_aware().isoformat()）→ naive 北京墙上时间入库
            generated_at = datetime.fromisoformat(generated_at).replace(tzinfo=None)
        except ValueError:
            generated_at = None
    if not isinstance(generated_at, datetime):
        generated_at = now_bj_naive()

    row = SituationCardRecord(
        enterprise_id=_resolve_eid(),
        situation_id=sid,
        priority=card.get("priority", "P2"),
        headline=(card.get("headline") or "")[:_HEADLINE_MAX],
        generated_at=generated_at,
        card_json=card,
    )
    async with async_session_factory() as s:
        async with s.begin():
            s.add(row)


async def get_card_by_uuid(situation_id: str, enterprise_id: int) -> dict | None:
    """按态势 id 取全量卡片；不存在/跨租户统一返 None（防存在性泄露）。"""
    async with async_session_factory() as s:
        row = await s.scalar(
            select(SituationCardRecord).where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == enterprise_id,
            )
        )
    return dict(row.card_json) if row else None


async def update_coa(situation_id: str, enterprise_id: int, coa_md: str) -> bool:
    """方案回填（与态势记录同行，多次生成后写赢）。

    不存在/跨租户 → rowcount 0 → 返回 False 不抛（caller 只 WARN）。
    """
    async with async_session_factory() as s:
        result = await s.execute(
            update(SituationCardRecord)
            .where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == enterprise_id,
            )
            .values(coa_md=coa_md, coa_generated_at=now_bj_naive())
        )
        await s.commit()
    return bool(result.rowcount)
