"""全项目数据迁移脚本目录（自 app/agent/defense/migrations 迁入，defense 业务已删除）。

每个迁移脚本独立可执行：`uv run python -m app.migrations.<name>`
不依赖 alembic（项目当前未初始化 alembic），适合 prod 运维一次性执行。
默认 dry-run，`--apply` 才落库。
"""
