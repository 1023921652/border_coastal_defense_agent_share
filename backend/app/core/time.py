"""统一时间工具：单一北京时区策略。

设计：
- DB 列保持 naive DATETIME（MySQL 不原生支持 TZ）
- 应用层统一写入 naive Beijing wall time（now_bj_naive）
- MySQL 连接 SET time_zone='+08:00'，让 NOW() / func.now() 与应用层一致
- 读取时由 attach_bj_tz() 显式 attach +08:00 → aware Beijing，输出 ISO 带 tz

替换散落在 auth/service.py / repository.py / threat_assessment/service.py /
defense/seed.py / seed_tracks.py / verify.py 的 6 份 _utcnow_naive() 副本。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

# 北京时区常量（公开，供 app/agent/tool/time.py 等复用）
BEIJING_TZ = ZoneInfo("Asia/Shanghai")


def now_bj_naive() -> datetime:
    """当前北京 wall time，naive（用于 DB 写入，与 NOW() 一致）。

    等价 datetime.now(BEIJING_TZ).replace(tzinfo=None)；封装意图清晰。
    """
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def now_bj_aware() -> datetime:
    """当前北京 wall time，aware（用于应用层比较 / 序列化）。"""
    return datetime.now(BEIJING_TZ)


def attach_bj_tz(dt: datetime) -> datetime:
    """读取后 attach +08:00 tz（DB 列无 tz，统一假设为北京 wall time）。

    - naive → assume Beijing，attach +08:00
    - aware Beijing → 原样返回
    - aware 其它时区 → astimezone 到北京
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BEIJING_TZ)
    return dt.astimezone(BEIJING_TZ)


def fmt_bj_iso(dt: datetime) -> str:
    """格式化为 ISO 8601 带 +08:00（LLM 友好）。

    输出形如 '2026-08-03 14:00:00+08:00'。
    不用 strftime('%z')（输出 +0800 无冒号，非 ISO 8601）；北京无 DST，固定 +08:00。
    """
    bj = attach_bj_tz(dt)
    return bj.strftime("%Y-%m-%d %H:%M:%S") + "+08:00"
