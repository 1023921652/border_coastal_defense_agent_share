"""系统时间查询 @tool —— 给主 agent 提供时间感知能力。

凡涉及相对时间词（今天/刚才/最近/现在/N 分钟前），主 agent 应先调本工具
拿真实系统时间作为锚点，再调其他业务工具（避免 LLM 时间幻觉）。
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from langchain_core.tools import tool

from app.core.time import BEIJING_TZ  # v3.0 时区统一：复用 core/time.py 常量

logger = logging.getLogger(__name__)

_BEIJING_TZ = BEIJING_TZ  # 兼容原名（如本文件内部仍有引用）


@tool
async def get_current_time() -> str:
    """获取当前系统时间（三种格式：ISO UTC / 北京时间 / Unix 时间戳）。

    适用场景（必须先调本工具再调其他工具）：
    - 用户问"现在几点""当前时间""今天日期"
    - 用户使用相对时间词：今天 / 昨天 / 本周 / 最近 / 刚才 / 刚刚 / N 分钟前 / N 小时前 / 目前 / 当前 / 实时
    - 用户问"最近有哪些目标 / 评估 / 心跳异常"——需用当前时间倒推时间窗口
    - 任何需要与数据库时间字段（detected_at / assessed_at / last_heartbeat_at / created_at）比对时

    返回（三种格式同时给出，由 LLM 按需取用）：
    - beijing：北京时间字符串（人读用，符合中国军事系统习惯）
    - iso_utc：ISO 8601 UTC（机器比对用）
    - unix_ts：Unix 时间戳（秒，DB 比对用）
    """
    now_utc = datetime.now(timezone.utc)
    now_bj = now_utc.astimezone(_BEIJING_TZ)
    logger.info(
        "get_current_time called: utc=%s beijing=%s",
        now_utc.isoformat(), now_bj.isoformat(),
    )
    return (
        f"当前系统时间：\n"
        f"- beijing: {now_bj.strftime('%Y-%m-%d %H:%M:%S %Z')} (UTC+8)\n"
        f"- iso_utc: {now_utc.isoformat()}\n"
        f"- unix_ts: {int(now_utc.timestamp())}"
    )
