"""SituationCard ORM（单表，situation_cards）。

设计要点：
- situation_id 1~999 纯数字（new_situation_id() 循环取号）为业务关联键：
  前端按钮 / 主控对话 / 方案回填全部凭它定位，unique 索引兜底；号池满 999
  wrap 复用最旧槽位（save_card upsert 顶替，见 repository）
- card_json 全量卡片（JSON 列）：方案卡需回显关联态势内容，前端本地
  P0 卡可能已被关闭/顶替，回显数据必须由后端从库组装
- coa_md / coa_generated_at 可空：方案与态势的关联 = 同行回填（后写赢），
  未生成过方案的两列为 NULL；槽位被新态势顶替时一并置空
- report_md / expert_review 同理可空：任务简报（任务终结链路）与专家
  评审（打分+纠错标注）均同行后写赢，槽位顶替时一并置空
- 主查询路径：(enterprise_id, created_at) 按时间倒序；筛选路径
  (enterprise_id, priority)

时区约定：所有 DateTime 列存北京墙上时间 naive（项目 v3.0 约定）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import now_bj_naive
from app.db.mysql.base import Base


class SituationCardRecord(Base):
    """研判卡片记录（多租户隔离）。

    生命周期：推卡时 upsert（号池 wrap 复用槽位时整行顶替）→ （可选）
    方案生成后回填 coa_md；无状态机、无软删除——库内恒保留最近 999 条。
    """

    __tablename__ = "situation_cards"
    __table_args__ = (
        CheckConstraint(
            "priority IN ('P0','P1','P2')", name="ck_sitcard_priority",
        ),
        CheckConstraint("enterprise_id > 0", name="ck_sitcard_eid_positive"),
        Index("ix_sitcard_eid_created", "enterprise_id", "created_at"),
        Index("ix_sitcard_eid_priority", "enterprise_id", "priority"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # 业务关联键（1~999 纯数字，如 37）
    situation_id: Mapped[str] = mapped_column(
        String(16), nullable=False, unique=True, comment="态势 id，前端/主控/方案关联键",
    )

    # 冗余检索字段（全量数据在 card_json）
    priority: Mapped[str] = mapped_column(String(8), nullable=False, comment="P0/P1/P2")
    headline: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="卡片标题（截断由写入方保证）",
    )

    # 时间戳（北京墙上时间 naive）
    generated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="卡片生成时刻（与前端展示一致）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_bj_naive, nullable=False,
    )

    # 全量卡片（含 targets / synthesis / degraded_targets 等）
    card_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, comment="推卡全量 JSON（回显与方案输入）",
    )

    # 处置方案回填（与态势同行 = 关联；多次生成后写赢）
    coa_md: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="处置方案 markdown（NULL=未生成）",
    )
    coa_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="方案最近一次生成时间",
    )

    # 方案结构化快照（operator PlanGenerationOutput 去 plan_text；生成时同行回填，
    # 作为指挥员编辑 diff 对比的真相源；NULL=未生成或算子取数失败降级 md-only）
    coa_structured_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="方案结构化数据（operator 输出，原方案快照）",
    )
    # 指挥员修改后方案（同行覆盖；NULL=未修改）
    coa_override_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="指挥员修改后方案（结构化；NULL=未修改）",
    )
    coa_override_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="修改后方案最近一次提交时刻",
    )

    # 任务简报回填（任务终结 → 文书与报告生成智能体产出；同行后写赢）
    report_md: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="任务简报 markdown（NULL=未生成）",
    )
    report_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="任务简报最近一次生成时间",
    )

    # 专家评审（指挥端模态框打分与纠错标注回传；同行覆盖）
    expert_review: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="专家评审（score/annotations/comment；NULL=未评审）",
    )
    expert_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="专家评审最近一次提交时刻",
    )
