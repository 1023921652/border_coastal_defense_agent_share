"""态势卡片 async SQL DAO（无业务逻辑）。

风格参照 app/notifications/repository.py：SQL 错误抛原异常由 caller
决策（assembly 侧 WARN 不阻断推卡 / service 侧转 ⚠️ 文案）。

关键函数：
- new_situation_id：1~9999 纯数字循环取号（值班员口述友好）
- save_card：推卡落库（upsert——槽位循环复用，新态势顶替旧行）
- get_card_by_uuid：按态势 id 取全量卡片
- get_latest_card：取最近一张态势卡（coa-request 关联 situationId 用）
- arecent_target_history：最近 N 张卡 → 每目标意图+威胁研判历史（insight W2/W3）
- get_coa_record：按态势 id 取整行方案相关字段（含 structured / override）
- update_coa：处置指令回填（targets-only 结构化载荷，同 situation_id 后写赢；
  coa_md 列已停用——md 方案文本废除，列保留免迁移不读写）
- update_coa_override：coa-post 定稿回写（6.4 修订：task_id + override
  同行覆盖；换 taskId 重推条件清简报列防旧简报串新任务）
- get_card_by_task_id：按 taskId 取卡（task-complete 预校验/简报取材）
- update_card_report：任务简报回填（卡行 report_md 后写赢）
- update_expert_review：专家评审回写（打分+纠错标注，同行覆盖）

态势 id 语义：1~9999 纯数字（V1.0 契约 3.1.4 口径；16 位 hex 对值班员
口述不友好，v2 改制）。号池满 9999 后 wrap 回 1 覆盖最旧槽位
（save_card upsert 顶替）——推卡一轮 30-120s，9999 槽足够循环；取号并发
窗口极小，撞号由 upsert 后写赢兜底不炸。

租户语义（写入方决定）：态势卡由后台研判链产出（activator 后台 task，
无用户请求上下文），属系统级数据——读写一律固定 tracks_system_tenant_id，
不取调用方 contextvar。曾按「写入 contextvar 回退 / 查询值班员租户」设计，
值班员企业 ≠ 系统租户时查询恒空（实测踩坑），两侧统一后消除。
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import case, select, text, update
from sqlalchemy.dialects.mysql import insert as mysql_insert

from app.core.config import settings
from app.core.time import now_bj_naive
from app.db.mysql.session import async_session_factory
from app.situation.models import SituationCardRecord

logger = logging.getLogger(__name__)

_HEADLINE_MAX = 128
_SID_MAX = 9999


async def new_situation_id() -> str:
    """1~9999 纯数字循环取号：数字型 situation_id 的 MAX % 9999 + 1。

    REGEXP 只取纯数字行——存量 16 位 hex 旧数据不参与 MAX；首号（空表）为 1。
    MAX=9999 → wrap 回 1（配合 save_card upsert 顶替最旧槽位）。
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

    卡片为 V1.0 3.1.5 新契约（situationId/createTime 键，无 priority）。
    撞 unique(situation_id)（号池 wrap 复用槽位 / 并发取号）→ 整行覆盖：
    新态势顶替旧态势，coa_md/coa_generated_at/task_id/report 列置 NULL
    ——旧方案与旧任务简报不得串到新态势。
    """
    sid = card.get("situationId") or ""
    if not sid:
        raise ValueError("card 缺少 situationId（应由 assemble_and_publish 注入）")

    generated_at = None
    create_time = card.get("createTime")
    if isinstance(create_time, str):
        try:
            # 北京墙上时间字符串（YYYY-MM-DD HH:MM:SS）→ naive datetime 入库
            generated_at = datetime.strptime(create_time, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            generated_at = None
    if not isinstance(generated_at, datetime):
        generated_at = now_bj_naive()

    now = now_bj_naive()
    #   两步各干什么
    #
    #   stmt = mysql_insert(SituationCardRecord).values(...)          # ① 造一条 INSERT
    #   stmt = stmt.on_duplicate_key_update(...)                      # ② 给它加"撞键改写"子句，重新赋回 stmt
    #
    #   最终发给 MySQL 的是一条原子 SQL，语义是「INSERT ... ON DUPLICATE KEY UPDATE ...」：
    #
    #   INSERT INTO situation_cards (situation_id, headline, ..., coa_md, ...)
    #   VALUES (5, 'T-17 威胁严重...', ..., NULL, ...)
    #   ON DUPLICATE KEY UPDATE
    #       headline      = VALUES(headline),      -- 数据列 ← 新卡的值
    #       generated_at  = VALUES(generated_at),
    #       card_json     = VALUES(card_json),
    #       coa_md        = NULL,                  -- 衍生列 ← 清零
    #       coa_override_json = NULL,
    #       expert_review = NULL, ...
    #
    #   MySQL 执行时的两条分支：
    #
    #   - situation_id=5 不存在 → 按普通 INSERT 插新行（用 values(...) 里的值）
    #   - situation_id=5 已存在（撞唯一键）→ 不报错、不插，改为更新旧行，赋值取 ON DUPLICATE KEY UPDATE 里写的
    stmt = mysql_insert(SituationCardRecord).values(
        enterprise_id=settings.tracks_system_tenant_id,
        situation_id=sid,
        headline=(card.get("headline") or "")[:_HEADLINE_MAX],
        generated_at=generated_at,
        created_at=now,
        card_json=card,
        coa_md=None,
        coa_generated_at=None,
        coa_structured_json=None,
        coa_override_json=None,
        coa_override_at=None,
        task_id=None,
        report_md=None,
        report_generated_at=None,
        expert_review=None,
        expert_reviewed_at=None,
    )
    stmt = stmt.on_duplicate_key_update(
        headline=stmt.inserted.headline,
        generated_at=stmt.inserted.generated_at,
        created_at=stmt.inserted.created_at,
        card_json=stmt.inserted.card_json,
        coa_md=None,
        coa_generated_at=None,
        coa_structured_json=None,
        coa_override_json=None,
        coa_override_at=None,
        task_id=None,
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


async def get_latest_card() -> dict | None:
    """取最近一张态势卡（created_at 倒序首行）。

    coa-request 新链路的 situationId 关联源：方案帧挂最新研判卡
    （无态势输入参数，取号轮 30-120s 一张足够新）。无卡返 None
    （调用方走 ⚠️ 文案不推送）。
    """
    async with async_session_factory() as s:
        row = await s.scalar(
            select(SituationCardRecord)
            .where(SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id)
            .order_by(SituationCardRecord.created_at.desc())
            .limit(1)
        )
    return dict(row.card_json) if row else None


async def arecent_target_history(limit: int = 20) -> dict[str, list[dict]]:
    """最近 N 张态势卡 → 每目标研判历史（insight W2「历史意图」/ W3「历史威胁」数据源）。

    created_at 倒序取 N 行（只选 generated_at/card_json 两列减负载），抽取
    card_json.targets 的 intentLabel/intentConfidence 与威胁三键
    （threatIndex/threatLevel/threatLevelLabel——装配链每轮必写，算子失败轮
    取降级默认 0/low/低）按目标聚合，**最新在前**（与 operator_log/spans
    流水序一致）。ts 取 generated_at（卡片 createTime=研判轮时刻，语义正确于
    落库时间）。行级防御不抛：card_json 畸形 / targets 非列表 / uuid 非空
    字符串均跳过该行；各键缺席透传 None（前端 '--' 兜底）。
    """
    async with async_session_factory() as s:
        rows = (
            (
                await s.execute(
                    select(
                        SituationCardRecord.generated_at,
                        SituationCardRecord.card_json,
                    )
                    .where(
                        SituationCardRecord.enterprise_id
                        == settings.tracks_system_tenant_id
                    )
                    .order_by(SituationCardRecord.created_at.desc())
                    .limit(limit)
                )
            )
            .all()
        )
    history: dict[str, list[dict]] = {}
    for generated_at, card in rows:  # 倒序遍历：最新在前
        if not isinstance(card, dict):
            continue
        targets = card.get("targets")
        if not isinstance(targets, list):
            continue
        ts = (generated_at if generated_at else now_bj_naive()).isoformat()
        for t in targets:
            if not isinstance(t, dict):
                continue
            tid = t.get("uuid")
            if not isinstance(tid, str) or not tid:
                continue
            history.setdefault(tid, []).append(
                {
                    "ts": ts,
                    "intentLabel": t.get("intentLabel"),
                    "intentConfidence": t.get("intentConfidence"),
                    "threatIndex": t.get("threatIndex"),
                    "threatLevel": t.get("threatLevel"),
                    "threatLevelLabel": t.get("threatLevelLabel"),
                    # 解释面可选键（透视页 W2 BetP 分布 / W3 准则雷达图；
                    # 旧卡无此键 → None，前端 optional 防御）
                    "intentBetp": t.get("intentBetp"),
                    "threatCriteria": t.get("threatCriteria"),
                }
            )
    return history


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
        "coa_structured_json": (
            dict(row.coa_structured_json) if row.coa_structured_json else None
        ),
        "coa_override_json": (
            dict(row.coa_override_json) if row.coa_override_json else None
        ),
        "coa_override_at": row.coa_override_at,
        "expert_review": (
            dict(row.expert_review) if row.expert_review else None
        ),
        "expert_reviewed_at": row.expert_reviewed_at,
        "card_json": dict(row.card_json),
    }


async def update_coa(situation_id: str, structured: dict) -> bool:
    """处置方案回填（与态势记录同行，多次生成后写赢）。

    structured 为 operator generate_defense_plan 原文五键全量（含值班员
    指令/约束追加段）。不存在 → rowcount 0 → 返回 False 不抛（caller 只 WARN）。
    """
    values: dict = {"coa_structured_json": structured, "coa_generated_at": now_bj_naive()}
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


async def update_coa_override(situation_id: str, override: dict, task_id: str) -> bool:
    """coa-post 定稿回写（6.4 修订：task_id + override 同行覆盖）。

    不存在行返 False（caller 走 404）。多次提交同行覆盖（后写赢）；
    **换 taskId 重推条件清简报列**（同 taskId 幂等重推保留——简报对既往
    执行负责）：同一张卡先后下发 taskId=A（简报已落）再下发 taskId=B，
    A 的简报不得串到 B。

    实现取「事务内先读旧行 task_id 再 UPDATE」而非单条 SQL 级 CASE：
    SQLAlchemy .values() 生成的 SET 子句按列序重排不保参数序，且 MySQL
    单表 UPDATE 的 SET 从左到右求值（非标准 SQL 全取旧值）——CASE 引用
    的 task_id 若被排在赋新值之后则恒真、简报永不清（真库实测双重踩坑）。
    """
    async with async_session_factory() as s:
        async with s.begin():
            # 取 (id, 旧 task_id)：行不存在 → row None 返 False；行存在但
            # task_id=NULL（首次下发）是合法态，不得误判行缺席
            row = (
                await s.execute(
                    select(SituationCardRecord.id, SituationCardRecord.task_id).where(
                        SituationCardRecord.situation_id == situation_id,
                        SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
                    )
                )
            ).first()
            if row is None:
                return False
            keep_report = row[1] == task_id
            await s.execute(
                update(SituationCardRecord)
                .where(
                    SituationCardRecord.situation_id == situation_id,
                    SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
                )
                .values(
                    coa_override_json=override,
                    coa_override_at=now_bj_naive(),
                    task_id=task_id,
                    report_md=(
                        SituationCardRecord.report_md if keep_report else None
                    ),
                    report_generated_at=(
                        SituationCardRecord.report_generated_at if keep_report else None
                    ),
                )
            )
    return True


async def get_card_by_task_id(task_id: str) -> dict | None:
    """按 taskId 取卡整行（任务终结预校验 + 简报取材共用）；不存在返 None。

    task_id 非唯一（普通索引）——同 taskId 理论落多行时取最新（id 倒序
    LIMIT 1）。简报取材字段一次取全：plan=override??structured 由 caller
    决定优先级，headline 从 card_json 取（畸形时 caller 降级空标题）。
    """
    async with async_session_factory() as s:
        row = await s.scalar(
            select(SituationCardRecord)
            .where(
                SituationCardRecord.task_id == task_id,
                SituationCardRecord.enterprise_id == settings.tracks_system_tenant_id,
            )
            .order_by(SituationCardRecord.id.desc())
            .limit(1)
        )
    if not row:
        return None
    return {
        "task_id": row.task_id,
        "situation_id": row.situation_id,
        "card_json": dict(row.card_json) if row.card_json else None,
        "coa_override_json": (
            dict(row.coa_override_json) if row.coa_override_json else None
        ),
        "coa_structured_json": (
            dict(row.coa_structured_json) if row.coa_structured_json else None
        ),
        "report_md": row.report_md,
    }


async def update_card_report(task_id: str, report_md: str) -> bool:
    """任务简报回填（卡行 report_md + report_generated_at 后写赢）。

    不存在行返 False（caller 只 WARN——简报已生成，推送不因落库失败阻塞）。
    task_id 非唯一理论多行时只更新最新一行——原生 SQL ORDER BY id DESC
    LIMIT 1 防互踩（SQLAlchemy update() 构造器不支持 order_by/limit 链式，
    曾 AttributeError 致回填静默失败，e2e 实测踩坑；同 new_situation_id
    原生 SQL 先例）。
    """
    async with async_session_factory() as s:
        result = await s.execute(
            text(
                "UPDATE situation_cards SET report_md = :md, "
                "report_generated_at = :ts "
                "WHERE task_id = :tid AND enterprise_id = :eid "
                "ORDER BY id DESC LIMIT 1"
            ),
            {
                "md": report_md,
                "ts": now_bj_naive(),
                "tid": task_id,
                "eid": settings.tracks_system_tenant_id,
            },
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
