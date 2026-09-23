"""token 用量增量合并纯函数（无 IO，永不抛）。

增量形状（内存聚合 / flush 回滚 / 端点 pending 叠加三方共用，
与 token_usages 表「日行」同构——DB 负责累计，内存只存增量）：
{
  "<model_name>": {
    "days": {"2026-08-24": {"input_tokens": 0, "output_tokens": 0,
                             "total_tokens": 0, "requests": 0}},
    "last_used_at": "2026-08-24 14:00:00+08:00"
  }
}

合并语义：base + inc 同形相加——days 逐日四计数加法，
last_used_at 取字典序 max（fmt_bj_iso 固定格式，字典序即时间序）。

脏数据防御原则：逐层降级重建（非 dict → {}，非 int → 0），**永不抛**
——统计是旁路可观测性，宁可少量丢数不做格式崩溃。
"""
from __future__ import annotations

from typing import Any

_TOTAL_KEYS = ("input_tokens", "output_tokens", "total_tokens", "requests")


def _as_dict(v: Any) -> dict:
    """非 dict 一律降级为空 dict（脏数据防御）。"""
    return v if isinstance(v, dict) else {}


def _safe_int(v: Any) -> int:
    """非 int（含 None / str / float 脏数据）按 0 处理。"""
    if isinstance(v, bool):  # bool 是 int 子类，显式排除
        return 0
    return v if isinstance(v, int) else 0


def _zero_day() -> dict:
    return {k: 0 for k in _TOTAL_KEYS}


def merge_increment(base: dict, inc: dict) -> dict:
    """把增量 inc 合并进 base（就地更新并返回 base）。永不抛。

    base / inc 均为 {<model>: {"days": {...}, "last_used_at": str}} 形状；
    消费方：aggregator._merge_back（flush 失败回滚）与端点 pending 叠加前
    的多用户增量合并。
    """
    for name, inc_model_raw in _as_dict(inc).items():
        inc_model = _as_dict(inc_model_raw)
        bm = _as_dict(_as_dict(base).setdefault(str(name), {"days": {}, "last_used_at": ""}))
        days = _as_dict(bm.get("days"))
        for d, dv_raw in _as_dict(inc_model.get("days")).items():
            dv = _as_dict(dv_raw)
            tgt = days.setdefault(str(d), _zero_day())
            for k in _TOTAL_KEYS:
                tgt[k] = _safe_int(tgt.get(k)) + _safe_int(dv.get(k))
        bm["days"] = days
        bm["last_used_at"] = max(
            bm.get("last_used_at") or "", inc_model.get("last_used_at") or ""
        )
    return base
