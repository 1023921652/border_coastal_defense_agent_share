"""TraceSpan ORM（单表，trace_spans）——全链路 span 流水。

设计要点（schema 决策见 app/migrations/add_trace_spans.py）：
- id 自增即全局单调序（单 flusher 串行批量插入，与入 buffer 顺序一致），
  前端 W7 items 的 seq 字段直返 id——不设独立 seq 列；
- 不设 span_id/parent_span_id：扁平流水 + trace_id/stage_no/target_id 三维
  分组已满足 L1 渲染（原型 span 树形层次无后端数据源）；
- trace_id 可空：NULL=散 span（主控对话手动 consult 等无链路上下文的
  接口调用）——W7 显示，L1 trace 列表排除；
- payload_json 为完整过程数据 {"request","response","error","attributes"}，
  写前截断防护见 recorder；
- ts 北京墙上时间 naive（项目 v3.0 约定）；
- enterprise_id 恒 tracks_system_tenant_id（后台链路写入方决定，镜像
  situation.repository 租户铁律）。

六阶段（stage_no，透视大屏叙事口径）：
  1 感知接入 / 2 目标研判 / 3 态势综合 / 4 方案生成 / 5 执行监控 / 6 任务复盘
agent 枚举：supervisor（主控调度叙事）/ research（研判链）/ operator（算子）/
  c2（指控接口）/ plan（方案）/ report（简报）
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    JSON,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import now_bj_naive
from app.db.mysql.base import Base


class TraceSpan(Base):
    """一次链路环节 / 接口调用的 span 记录（只增不改，GC 按 ts 滚动清理）。"""

    __tablename__ = "trace_spans"
    __table_args__ = (
        Index("idx_trace", "trace_id", "id"),
        Index("idx_ts", "ts"),
        Index("idx_agent_id", "agent", "id"),
        Index("idx_target", "target_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trace_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="链路 id（NULL=散 span）",
    )
    stage_no: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="业务阶段 1~6",
    )
    agent: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="research|operator|c2|plan|report",
    )
    interface: Mapped[str] = mapped_column(
        String(48), nullable=False, comment="接口/span 名（W7 与 L1 共用）",
    )
    name: Mapped[str] = mapped_column(String(96), nullable=False, comment="人读名（中文）")

    target_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="单目标算子有值；链路级 NULL",
    )
    task_id: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="situation_id（有卡后回填）",
    )

    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    input_summary: Mapped[str | None] = mapped_column(
        String(384), nullable=True, comment="列表页轻量摘要",
    )
    output_summary: Mapped[str | None] = mapped_column(String(384), nullable=True)
    payload_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="完整过程数据 request/response/error/attributes",
    )
    error_text: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="失败原因（截断 600 字）",
    )

    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_bj_naive)
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
