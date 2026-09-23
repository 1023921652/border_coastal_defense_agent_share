"""Prometheus 指标（chat history 子包）。

挂载 /metrics 端点由部署层决定（建议加 InternalOnly 中间件或独立管理端口）。
此处仅定义指标 + 提供 inc/observe helper。

指标：
- chat_messages_persisted_total{status, source}    消息持久化计数
- chat_history_search_duration_seconds             搜索耗时直方图
- chat_export_bytes_total                          导出字节计数
- chat_file_circuit_breaker_state{state}           文件熔断状态 gauge
- chat_asset_upload_total{mime, dedup, error}      资产上传计数
- chat_asset_upload_bytes_total                    资产上传字节
- chat_asset_upload_duration_seconds               资产上传耗时
- chat_asset_thumb_failures_total                  缩略图生成失败计数
- chat_asset_orphan_count                          孤儿资产数（GC 输入）
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

try:
    from prometheus_client import Counter, Gauge, Histogram
    _persist_total = Counter(
        "chat_messages_persisted_total",
        "Chat messages persisted (status: ok|fail; source: mysql|file|keywords)",
        ["status", "source"],
    )
    _search_duration = Histogram(
        "chat_history_search_duration_seconds",
        "Chat history search latency in seconds",
        buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
    )
    _export_bytes = Counter(
        "chat_export_bytes_total",
        "Chat export produced bytes",
    )
    _cb_state = Gauge(
        "chat_file_circuit_breaker_state",
        "File circuit breaker state (1=open, 0=otherwise)",
        ["state"],
    )
    _asset_upload_total = Counter(
        "chat_asset_upload_total",
        "Chat asset upload count",
        ["mime", "dedup", "error"],
    )
    _asset_upload_bytes = Counter(
        "chat_asset_upload_bytes_total",
        "Chat asset upload bytes (input)",
    )
    _asset_upload_duration = Histogram(
        "chat_asset_upload_duration_seconds",
        "Chat asset upload latency in seconds",
        buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
    )
    _asset_thumb_failures = Counter(
        "chat_asset_thumb_failures_total",
        "Chat asset thumbnail generation failures",
    )
    _asset_orphan_count = Gauge(
        "chat_asset_orphan_count",
        "Chat asset orphan count (GC pending)",
    )
    _ttl_messages_deleted = Counter(
        "chat_ttl_messages_deleted_total",
        "Chat messages deleted by TTL GC",
        ["enterprise_id"],
    )
    _ttl_assets_deleted = Counter(
        "chat_ttl_assets_deleted_total",
        "Chat assets hard-deleted by TTL GC",
        ["enterprise_id"],
    )
    _ttl_gc_runs = Counter(
        "chat_ttl_gc_runs_total",
        "TTL GC loop iterations",
    )
    _ttl_gc_errors = Counter(
        "chat_ttl_gc_errors_total",
        "TTL GC errors (per-enterprise failures)",
    )
    _PROM_ENABLED = True
except Exception as e:                                  # pragma: no cover
    logger.warning("prometheus_client unavailable, metrics disabled: %s", e)
    _PROM_ENABLED = False
    _persist_total = None
    _search_duration = None
    _export_bytes = None
    _cb_state = None
    _asset_upload_total = None
    _asset_upload_bytes = None
    _asset_upload_duration = None
    _asset_thumb_failures = None
    _asset_orphan_count = None
    _ttl_messages_deleted = None
    _ttl_assets_deleted = None
    _ttl_gc_runs = None
    _ttl_gc_errors = None


def inc_persist(status: str, source: str) -> None:
    if _PROM_ENABLED and _persist_total is not None:
        try:
            _persist_total.labels(status=status, source=source).inc()
        except Exception:
            pass


def observe_search_duration(seconds: float) -> None:
    if _PROM_ENABLED and _search_duration is not None:
        try:
            _search_duration.observe(seconds)
        except Exception:
            pass


def inc_export_bytes(n: int) -> None:
    if _PROM_ENABLED and _export_bytes is not None:
        try:
            _export_bytes.inc(n)
        except Exception:
            pass


def set_circuit_state(state: str) -> None:
    """state ∈ {closed, open, half_open}。gauge 仅 open=1，其余=0。"""
    if _PROM_ENABLED and _cb_state is not None:
        try:
            for s in ("closed", "open", "half_open"):
                _cb_state.labels(state=s).set(1 if s == state else 0)
        except Exception:
            pass


# ============ Asset metrics（Phase 2）============
def record_upload(
    *, bytes_in: int, duration: float,
    mime: str, dedup: bool, error: str = "none",
) -> None:
    """上传一次的 metrics（counter + bytes + duration）。"""
    if not _PROM_ENABLED:
        return
    try:
        if _asset_upload_total is not None:
            _asset_upload_total.labels(
                mime=mime, dedup="true" if dedup else "false", error=error,
            ).inc()
        if _asset_upload_bytes is not None and error == "none":
            _asset_upload_bytes.inc(bytes_in)
        if _asset_upload_duration is not None and error == "none":
            _asset_upload_duration.observe(duration)
    except Exception:
        pass


def record_thumb_failure() -> None:
    if _PROM_ENABLED and _asset_thumb_failures is not None:
        try:
            _asset_thumb_failures.inc()
        except Exception:
            pass


def set_orphan_count(n: int) -> None:
    if _PROM_ENABLED and _asset_orphan_count is not None:
        try:
            _asset_orphan_count.set(n)
        except Exception:
            pass


# ============ TTL metrics（月度过期回收）============
def inc_ttl_messages_deleted(enterprise_id: int, n: int = 1) -> None:
    if _PROM_ENABLED and _ttl_messages_deleted is not None:
        try:
            _ttl_messages_deleted.labels(enterprise_id=str(enterprise_id)).inc(n)
        except Exception:
            pass


def inc_ttl_assets_deleted(enterprise_id: int, n: int = 1) -> None:
    if _PROM_ENABLED and _ttl_assets_deleted is not None:
        try:
            _ttl_assets_deleted.labels(enterprise_id=str(enterprise_id)).inc(n)
        except Exception:
            pass


def inc_ttl_gc_run() -> None:
    if _PROM_ENABLED and _ttl_gc_runs is not None:
        try:
            _ttl_gc_runs.inc()
        except Exception:
            pass


def inc_ttl_gc_error() -> None:
    if _PROM_ENABLED and _ttl_gc_errors is not None:
        try:
            _ttl_gc_errors.inc()
        except Exception:
            pass
