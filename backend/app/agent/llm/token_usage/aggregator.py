"""token 用量内存聚合 + 周期 flush + 孤儿 GC。

并发模型：单 pod 单 uvicorn worker（项目部署铁律），聚合发生在单一
event loop 内——**无 await 的同步读改写段天然原子，不需要 asyncio.Lock**
（引入锁反而在快照/清空之间制造 await 间隙）。跨 pod 靠 token_usages 表
INSERT ... ON DUPLICATE KEY UPDATE 原子累加（最终一致，无丢失）。

内存形状 = **日粒度增量**（DB 负责累计，内存不维护模型级累计四计数）：
_agg[(tenant_id, user_id)] = {<model>: {"days": {<YYYY-MM-DD>: 四计数},
                                        "last_used_at": iso}}

失败补偿：flush 单用户失败 → 增量 merge 回内存下轮重试（不丢数）；
DB 长期不可用时内存持续保留（量级极小：用户数 × 模型数个 dict 条目）。
"""
from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from typing import Optional

from app.agent.llm.token_usage.merging import _TOTAL_KEYS, _safe_int, merge_increment
from app.agent.llm.token_usage.repository import adelete_orphans, aflush_user_usage
from app.core.config import settings
from app.core.time import fmt_bj_iso, now_bj_naive

logger = logging.getLogger("token_usage")

_agg: dict[tuple[int, int], dict[str, dict]] = {}
# 连续空 scope 计数：>阈值打一条聚合 WARN（stream_usage 失效探测）
_empty_scopes = 0
_EMPTY_SCOPE_WARN_THRESHOLD = 20
# 内存 key 数防御上限（正常 = 活跃用户数级别）
_AGG_KEY_WARN_THRESHOLD = 10000


def _zero_inc() -> dict:
    return {"days": {}, "last_used_at": ""}


async def arecord(*, user_id: int, tenant_id: int, usage: dict) -> None:
    """把 usage_scope 收尾快照累加进内存（同步段原子，永不抛）。"""
    global _empty_scopes
    if not usage:
        return
    today = now_bj_naive().strftime("%Y-%m-%d")
    now_iso = fmt_bj_iso(now_bj_naive())
    val = _agg.setdefault((tenant_id, user_id), {})
    # 以下整段无 await：单 event loop 下原子
    for model, um in usage.items():
        mv = val.setdefault(str(model), _zero_inc())
        dv = mv["days"].setdefault(today, {k: 0 for k in _TOTAL_KEYS})
        for k in ("input_tokens", "output_tokens", "total_tokens"):
            dv[k] += max(0, _safe_int(um.get(k)))  # UsageMetadata 为 plain dict
        dv["requests"] += 1
        mv["last_used_at"] = max(mv.get("last_used_at") or "", now_iso)
    _empty_scopes = 0
    if len(_agg) > _AGG_KEY_WARN_THRESHOLD:
        logger.warning("[token-usage] _agg key 数异常: %d", len(_agg))


def note_empty_scope() -> None:
    """usage_scope 收尾时 usage 为空调用（宁缺勿假，不做估算上报）。"""
    global _empty_scopes
    _empty_scopes += 1
    if _empty_scopes == _EMPTY_SCOPE_WARN_THRESHOLD:
        logger.warning(
            "[token-usage] 连续 %d 个请求未采集到 usage（可能 stream_usage 未生效）",
            _EMPTY_SCOPE_WARN_THRESHOLD,
        )


def _merge_back(key: tuple[int, int], inc: dict[str, dict]) -> None:
    """flush 失败的增量 merge 回内存（加法合并，复用 merging 的脏数据防御）。"""
    base = _agg.setdefault(key, {})
    merge_increment(base, inc)


async def aflush_all() -> int:
    """快照换出 → 逐用户落库；失败增量保留。返回成功 flush 的用户数。"""
    global _agg
    if not _agg:
        return 0
    snapshot = _agg
    _agg = {}  # 同步段原子换出：与 arecord 无交错点
    flushed = 0
    for (tid, uid), inc in snapshot.items():
        try:
            await aflush_user_usage(enterprise_id=tid, user_id=uid, inc=inc)
            flushed += 1
        except Exception:
            logger.error(
                "[token-usage] flush user=%s tenant=%s failed, kept for retry",
                uid, tid, exc_info=True,
            )
            _merge_back((tid, uid), inc)
    return flushed


async def token_usage_flush_loop() -> None:
    """周期 flush + 孤儿 GC（lifespan 后台任务）。

    GC 与 flush 共用本循环（独立定时器徒增任务数）：累计时间达到
    token_usage_orphan_gc_interval_sec 时清一批 user 已不在企业的残留行。
    """
    await asyncio.sleep(10)  # 避开启动风暴（仿 _notif_gc_loop）
    gc_acc = 0.0
    gc_interval = max(60.0, float(settings.token_usage_orphan_gc_interval_sec))
    while True:
        try:
            n = await aflush_all()
            if n:
                logger.info("[token-usage] flushed %d users", n)
            gc_acc += settings.token_usage_flush_interval_sec
            if gc_acc >= gc_interval:
                gc_acc = 0.0
                deleted = await adelete_orphans()
                if deleted:
                    logger.info("[token-usage] orphan gc deleted %d rows", deleted)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.warning("[token-usage] flush loop error", exc_info=True)
        try:
            await asyncio.sleep(settings.token_usage_flush_interval_sec)
        except asyncio.CancelledError:
            return


async def shutdown_flush() -> None:
    """关闭期最终 flush（调用前应先 cancel flush loop，避免并发写）。"""
    try:
        n = await aflush_all()
        if n:
            logger.info("[token-usage] shutdown flushed %d users", n)
    except Exception:
        logger.error("[token-usage] shutdown flush failed", exc_info=True)


def snapshot_pending(tenant_id: int, user_id: int) -> Optional[dict[str, dict]]:
    """端点读用：取该用户未 flush 的内存增量（深拷贝，不换出）。"""
    v = _agg.get((tenant_id, user_id))
    return deepcopy(v) if v else None


def snapshot_all_for_tenant(tenant_id: int) -> dict[int, dict[str, dict]]:
    """企业端点读用：取该租户全部用户未 flush 的内存增量（深拷贝，不换出）。

    返回 {user_id: {<model>: {"days": ..., "last_used_at": ...}}}。
    """
    out: dict[int, dict[str, dict]] = {}
    for (tid, uid), v in _agg.items():
        if tid == tenant_id and v:
            out[uid] = deepcopy(v)
    return out


def reset_for_tests() -> None:
    """测试隔离：清空聚合状态。"""
    global _agg, _empty_scopes
    _agg = {}
    _empty_scopes = 0
