"""边海空防业务模块（ORM 层）。

按业务模块组织原则（CLAUDE.md），所有业务表放 app/defense/ 子包，不放 app/schemas/
或 app/services/。当前仅 ORM；service 层在 app/agent/tool/_shared/repository.py
（共享给所有 subagent）。

5 张表：
- DefenseZone                  防区树（zone_path 物化路径）
- DefenseTarget                统一目标表（边/海/空三域合并）
- DefenseDevice                部署设备
- DefenseThreatAssessment      威胁评估审计（PACT 四因子分解）
- DefenseDeviceStatusHistory   设备状态流水

设计原则（复用 auth/models.py 惯例）：
- 主键 BigInteger + autoincrement
- 软删除：deleted_at IS NULL 过滤，硬删除由 DBA 归档
- 审计四件套：created_by / updated_by / deleted_at / version（乐观锁）
- 时间字段：server_default=func.now()，updated_at 加 onupdate=func.now()
- 状态字段：String(N) + 注释（不用 SQLAlchemy Enum）
- CHECK 约束：枚举兜底（MySQL 8.0+）
- 几何存储：DECIMAL(10,6) 双列经纬度 + BBox 复合索引（空间范围查询走预筛 + Python haversine）
"""
