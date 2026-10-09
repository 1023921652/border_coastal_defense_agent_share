"""LLM prompt 用的数据格式化工具（紧凑文本行，控制 token 开销）。"""

from __future__ import annotations

from app.schemas import TargetAssessment, TrackPoint


def format_window(points: list[TrackPoint], max_lines: int = 40) -> str:
    """航迹窗口 → 紧凑文本行（保留最近 max_lines 点，最早点折叠为省略行）。"""
    shown = points[-max_lines:]
    omitted = len(points) - len(shown)
    rows = []
    if omitted > 0:
        rows.append(f"（前 {omitted} 点省略）")
    for p in shown:
        tags = f" [{','.join(p.anomaly_tags)}]" if p.anomaly_tags else ""
        rows.append(f"{p.ts} lon{p.lon:.4f} lat{p.lat:.4f} sog{p.sog:.1f} cog{p.cog:.0f}{tags}")
    return "\n".join(rows)


def format_matrix(targets: list[TargetAssessment]) -> str:
    """研判矩阵 → 每目标一行的紧凑文本（态势综合算子输入）。"""
    rows = []
    for t in targets:
        pos = ""
        if t.position:
            pos = (
                f" pos({t.position.get('lon', '?')},{t.position.get('lat', '?')})"
                f" sog{t.position.get('sog', '?')} cog{t.position.get('cog', '?')}"
            )
        tags = f" [{','.join(t.anomaly_tags)}]" if t.anomaly_tags else ""
        status = "" if t.status == "ok" else f"（研判降级：{t.status}）"
        rows.append(
            f"{t.target_id} flag={t.flag} 意图={t.intent}(conf{t.intent_confidence:.2f})"
            f" 威胁={t.threat_score}分/{t.threat_level}{pos}{tags}{status}"
        )
    return "\n".join(rows)
