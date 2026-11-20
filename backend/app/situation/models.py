"""SituationCard ORM（单表，situation_cards）。

设计要点：
- situation_id 1~9999 纯数字（new_situation_id() 循环取号）为业务关联键：
  前端按钮 / 主控对话 / 方案回填全部凭它定位，unique 索引兜底；号池满 9999
  wrap 复用最旧槽位（save_card upsert 顶替，见 repository）
- card_json 全量卡片（JSON 列，V1.0 3.1.5 新契约）：方案卡需回显关联态势
  内容，前端本地卡可能已被关闭/顶替，回显数据必须由后端从库组装
- priority 列已随 V1.0 契约退役（卡片无 priority）：NOT NULL+CHECK 保留，
  save_card 恒写 'P2' 占位免迁移；索引 ix_sitcard_eid_priority 同保留
- coa_md / coa_generated_at 可空：方案与态势的关联 = 同行回填（后写赢），
  未生成过方案的两列为 NULL；槽位被新态势顶替时一并置空
- expert_review 可空：专家评审（打分+逐目标合理性判定）同行后写赢，
  槽位顶替时置空；任务简报已随 V1.0 任务链改挂 agent_tasks（taskId
  关联），本表 report 列退役不读写（存量列免迁移保留）
- 主查询路径：(enterprise_id, created_at) 按时间倒序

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
    方案生成后回填 coa_structured_json；无状态机、无软删除——库内恒保留最近 9999 条。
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

    # 业务关联键（1~9999 纯数字，如 37）
    situation_id: Mapped[str] = mapped_column(
        String(16), nullable=False, unique=True, comment="态势 id，前端/主控/方案关联键",
    )

    # 冗余检索字段（全量数据在 card_json）；priority 已退役恒 'P2' 占位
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

    # coa_md 列已停用（md 方案文本废除，列保留免迁移不读写）
    coa_md: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="处置方案 markdown（已停用）",
    )
    coa_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="方案最近一次生成时间",
    )

    # 方案结构化快照（operator generate_defense_plan 原文五键全量：
    # summary/targetPlans/timeline/resourceUsage/planText（含值班员指令
    # 追加段）；生成时同行回填，作为指挥员编辑 diff 对比的真相源；
    # NULL=未生成）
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

    # 任务简报回填列已随任务链改挂 agent_tasks（taskId 关联）退役：
    # 列保留免迁移不读写（简报真相源在任务表 report_md）

    # 专家评审（指挥端模态框打分与纠错标注回传；同行覆盖）
    expert_review: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="专家评审（score/target_reviews/comment；NULL=未评审）",
    )
    expert_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="专家评审最近一次提交时刻",
    )


class AgentTaskRecord(Base):
    """处置任务记录（agent_tasks 表，V1.0 6.4 任务链）。

    生命周期：指控员下发任务 → POST /api/v1/agent/task 按 taskId upsert
    （指控侧取号，backend 校验回显不生成）→ 任务执行完毕 → GET
    /api/v1/agent/task-complete?taskId= → 文书与报告生成智能体产简报 →
    report_md 同行后写赢 → report_result 帧回流指挥端。

    - task_id 由指控载荷携带（PK，同 taskId 重推覆盖 plan_json/create_time，
      report 列保留——简报对既往执行负责）
    - plan_json 为实际下发的任务定稿（算子方案六键，含值班员指令追加段）
    - situation_id 关联 situation_cards（经它取关联态势卡材料）
    - 租户恒系统租户（后台链路产出，镜像 situation_cards 铁律）
    """

    __tablename__ = "agent_tasks"

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True,
    )
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # 指控侧生成的任务号（业务主键；1~64 字符）
    task_id: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, comment="任务 id（指控侧生成）",
    )
    situation_id: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="关联态势 id（situation_cards.situation_id）",
    )

    # 任务定稿方案（POST /agent/task 载荷 plan 原文：headline/summary/
    # targetPlans/timeline/resourceUsage/planText）
    plan_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, comment="实际下发的任务定稿方案",
    )
    create_time: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="任务下发时刻（指控侧 createTime）",
    )

    # 任务简报（task-complete 后文书与报告生成智能体产出；同行后写赢）
    report_md: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="任务简报 markdown（NULL=未生成）",
    )
    report_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="简报最近一次生成时间",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_bj_naive, nullable=False,
    )
