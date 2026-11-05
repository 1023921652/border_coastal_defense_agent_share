"""态势卡片 async SQL DAO（无业务逻辑）。

风格参照 app/notifications/repository.py：SQL 错误抛原异常由 caller
决策（assembly 侧 WARN 不阻断推卡 / service 侧转 ⚠️ 文案）。

关键函数：
- new_situation_id：1~999 纯数字循环取号（值班员口述友好）
- save_card：推卡落库（upsert——槽位循环复用，新态势顶替旧行）
- get_card_by_uuid：按态势 id 取全量卡片
- get_coa_record：按态势 id 取整行方案相关字段（含 structured / override）
- update_coa：方案回填（同 situation_id 后写赢；structured 可选一并写）
- update_coa_override：指挥员修改后方案回写（同行覆盖 override 列）
- update_report：任务简报回填（任务终结链路，report_md 后写赢）
- update_expert_review：专家评审回写（打分+纠错标注，同行覆盖）

态势 id 语义：1~999 纯数字（16 位 hex 对值班员口述不友好，v2 改制）。
号池满 999 后 wrap 回 1 覆盖最旧槽位（save_card upsert 顶替）——推卡一轮
30-120s，999 槽足够循环；取号并发窗口极小，撞号由 upsert 后写赢兜底不炸。

租户语义（写入方决定）：态势卡由后台研判链产出（activator 后台 task，
无用户请求上下文），属系统级数据——读写一律固定 tracks_system_tenant_id，
不取调用方 contextvar。曾按「写入 contextvar 回退 / 查询值班员租户」设计，
值班员企业 ≠ 系统租户时查询恒空（实测踩坑），两侧统一后消除。
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select, text, update
from sqlalchemy.dialects.mysql import insert as mysql_insert

from app.core.config import settings
from app.core.time import now_bj_naive
from app.db.mysql.session import async_session_factory
from app.situation.models import SituationCardRecord

logger = logging.getLogger(__name__)

_HEADLINE_MAX = 128
_SID_MAX = 99999


async def new_situation_id() -> str:
    """1~999 纯数字循环取号：数字型 situation_id 的 MAX % 999 + 1。

    REGEXP 只取纯数字行——存量 16 位 hex 旧数据不参与 MAX；首号（空表）为 1。
    MAX=999 → wrap 回 1（配合 save_card upsert 顶替最旧槽位）。
    """
    async with async_session_factory() as s:
        # 原生 SQL：MySQL 的 CAST AS UNSIGNED 语法（dialect 渲染形态不可靠）
        max_num = await s.scalar(text(
            "SELECT MAX(CAST(situation_id AS UNSIGNED)) FROM situation_cards "
            "WHERE situation_id REGEXP '^[0-9]+$'"
        ))
    return str((max_num or 0) % _SID_MAX + 1)


async def save_card(card: dict) -> None:
    """推卡落库（upsert）。失败抛 SQLAlchemyError 由 caller 决策——
    assembly 侧仅 WARN，绝不阻断推卡主链路。

    撞 unique(situation_id)（号池 wrap 复用槽位 / 并发取号）→ 整行覆盖：
    新态势顶替旧态势，coa_md/coa_generated_at 置 NULL——旧方案不得串到新态势。
    """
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

    now = now_bj_naive()
    stmt = mysql_insert(SituationCardRecord).values(
        enterprise_id=settings.tracks_system_tenant_id,
        situation_id=sid,
        priority=card.get("priority", "P2"),
        headline=(card.get("headline") or "")[:_HEADLINE_MAX],
        generated_at=generated_at,
        created_at=now,
        card_json=card,
        coa_md=None,
        coa_generated_at=None,
        coa_structured_json=None,
        coa_override_json=None,
        coa_override_at=None,
        report_md=None,
        report_generated_at=None,
        expert_review=None,
        expert_reviewed_at=None,
    )
    stmt = stmt.on_duplicate_key_update(
        priority=stmt.inserted.priority,
        headline=stmt.inserted.headline,
        generated_at=stmt.inserted.generated_at,
        created_at=stmt.inserted.created_at,
        card_json=stmt.inserted.card_json,
        coa_md=None,
        coa_generated_at=None,
        coa_structured_json=None,
        coa_override_json=None,
        coa_override_at=None,
        report_md=None,
        report_generated_at=None,
        expert_review=None,
        expert_reviewed_at=None,
    )
    async with async_session_factory() as s:
        await s.execute(stmt)
        await s.commit()


async def get_card_by_uuid(situation_id: str) -> dict | None:
    """按态势 id 取全量卡片；不存在返 None。"""
    async with async_session_factory() as s:
        row = await s.scalar(
            select(SituationCardRecord).where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
            )
        )
    return dict(row.card_json) if row else None


async def get_coa_record(situation_id: str) -> dict | None:
    """按态势 id 取整行方案相关字段（含 structured / override）；不存在返 None。

    PUT 端点验证行存在 + envelope 推送组装 card 摘要用。
    """
    async with async_session_factory() as s:
        row = await s.scalar(
            select(SituationCardRecord).where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
            )
        )
    if not row:
        return None
    return {
        "situation_id": row.situation_id,
        "coa_md": row.coa_md,
        "coa_structured_json": (
            dict(row.coa_structured_json) if row.coa_structured_json else None
        ),
        "coa_override_json": (
            dict(row.coa_override_json) if row.coa_override_json else None
        ),
        "coa_override_at": row.coa_override_at,
        "report_md": row.report_md,
        "report_generated_at": row.report_generated_at,
        "expert_review": (
            dict(row.expert_review) if row.expert_review else None
        ),
        "expert_reviewed_at": row.expert_reviewed_at,
        "card_json": dict(row.card_json),
    }


async def update_coa(
    situation_id: str, coa_md: str, structured: dict | None = None
) -> bool:
    """方案回填（与态势记录同行，多次生成后写赢）。

    structured 非 None 时一并写 coa_structured_json（operator 原方案结构化快照）；
    None 时不改动既有 structured（用于「LLM 润色成功但算子取数失败」降级路径）。
    不存在 → rowcount 0 → 返回 False 不抛（caller 只 WARN）。
    """
    values: dict = {"coa_md": coa_md, "coa_generated_at": now_bj_naive()}
    if structured is not None:
        values["coa_structured_json"] = structured
    async with async_session_factory() as s:
        result = await s.execute(
            update(SituationCardRecord)
            .where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
            )
            .values(**values)
        )
        await s.commit()
    return bool(result.rowcount)


async def update_coa_override(situation_id: str, override: dict) -> bool:
    """指挥员修改后方案回写（同行覆盖 coa_override_json / coa_override_at）。

    不存在行返 False（caller 走 404）。多次提交同行覆盖（后写赢）。
    """
    async with async_session_factory() as s:
        result = await s.execute(
            update(SituationCardRecord)
            .where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
            )
            .values(coa_override_json=override, coa_override_at=now_bj_naive())
        )
        await s.commit()
    return bool(result.rowcount)


async def update_report(situation_id: str, report_md: str) -> bool:
    """任务简报回填（同行后写赢，report_md + report_generated_at 一并写）。

    不存在行返 False（caller 只 WARN——简报已生成，推送不因落库失败阻塞）。
    """
    async with async_session_factory() as s:
        result = await s.execute(
            update(SituationCardRecord)
            .where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
            )
            .values(report_md=report_md, report_generated_at=now_bj_naive())
        )
        await s.commit()
    return bool(result.rowcount)


async def update_expert_review(situation_id: str, review: dict) -> bool:
    """专家评审回写（同行覆盖 expert_review / expert_reviewed_at）。

    review 为 report-review 端点组装的完整评审体（score/annotations/comment
    等全量字段）。不存在行返 False（caller 走 404）。多次提交后写赢。
    """
    async with async_session_factory() as s:
        result = await s.execute(
            update(SituationCardRecord)
            .where(
                SituationCardRecord.situation_id == situation_id,
                SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
            )
            .values(expert_review=review, expert_reviewed_at=now_bj_naive())
        )
        await s.commit()
    return bool(result.rowcount)
