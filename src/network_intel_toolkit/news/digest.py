"""Retrieval views: markdown digest and the batch closeout report (§14.7)."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

__all__ = ["render_digest", "render_closeout"]


def _fmt_row(row: dict[str, Any]) -> str:
    score = row.get("score", 0)
    date = row.get("event_date", "")
    title = (row.get("title") or "").strip()
    source = row.get("source_name") or row.get("source") or ""
    grade = row.get("source_grade") or row.get("grade") or ""
    url = row.get("source_url") or row.get("url") or ""
    subject = row.get("core_subject") or ""
    track = row.get("crawler_track") or ""
    bits = f"- **[{score}]** {date} · {title}"
    meta = " · ".join(x for x in [f"`{source}`", f"{grade}" if grade else "", subject, track if track else ""] if x)
    return f"{bits}\n  - {meta}\n  - {url}"


def render_digest(
    rows: list[dict[str, Any]],
    *,
    title: str = "行业动态日报",
    window: str = "",
    generated_at: str = "",
) -> str:
    """Markdown digest grouped by board, then by date — the 'read me the news' view."""
    generated_at = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# {title}", ""]
    if window:
        lines += [f"> 窗口：{window}", ""]
    lines += [f"> 生成：{generated_at} · 共 {len(rows)} 条", ""]

    if not rows:
        lines += ["（窗口内无条目——先跑 selfcheck 判断是跑空了还是没新闻。）", ""]
        return "\n".join(lines)

    grade_dist = Counter(str(r.get("source_grade") or r.get("grade") or "?") for r in rows)
    lines += [f"- 信源等级：{' / '.join(f'{k}={v}' for k, v in sorted(grade_dist.items()))}", ""]

    by_board: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_board[r.get("board") or "未分板块"].append(r)

    for board in sorted(by_board, key=lambda b: (-len(by_board[b]), b)):
        board_rows = sorted(by_board[board], key=lambda r: (r.get("event_date", ""), -(r.get("score") or 0)))
        lines += [f"## {board}（{len(board_rows)}）", ""]
        lines += [_fmt_row(r) for r in board_rows]
        lines += [""]
    return "\n".join(lines)


def render_closeout(report: dict[str, Any]) -> str:
    """Batch closeout per §14.7: funnel, gates, reconciliation, tracks, anomalies."""
    lines = []
    w = report.get("window", {})
    lines.append(
        f"本批：{w.get('date', '?')}（{w.get('weekday', '?')}）{w.get('batch', '?')} 批，"
        f"窗口 {w.get('window_from', '?')}~{w.get('window_to', '?')}"
    )
    funnel = report.get("funnel", {})
    lines.append(
        f"判定漏斗：pass {funnel.get('pass', 0)} / grey {funnel.get('grey', 0)} / reject {funnel.get('reject', 0)}"
        f"（输入 {funnel.get('input', 0)}）"
    )
    for site, st in report.get("sources", {}).items():
        rows_n = st.get("rows", 0)
        rows_n = rows_n if isinstance(rows_n, int) else len(rows_n)
        lines.append(
            f"  - {site}: status={st.get('status')} note={st.get('note')} "
            f"候选={rows_n} 超窗={st.get('stats', {}).get('out_of_window', 0)} "
            f"缺日={st.get('stats', {}).get('date_missing', 0)}"
        )
    enrich = report.get("enrich", {})
    lines.append(f"补字段：LLM {enrich.get('llm', 0)} / 规则 {enrich.get('rule', 0)} / 失败 {enrich.get('failed', 0)}")
    gates = report.get("ingest", {})
    if gates.get("gate"):
        lines.append(f"⚠ 闸门硬停：{gates.get('gate')} — {gates.get('error', '')}")
    elif gates:
        lines.append(
            f"闸门：输入 {gates.get('input')} → G1剔 {gates.get('g1_dropped')} / 空壳 {gates.get('shells')} / "
            f"合规 {gates.get('compliant')} / 已存在 {gates.get('skipped_existing')} / 新鲜 {gates.get('fresh')} / "
            f"写入 {gates.get('written', '—')} / "
            f"对账 {'PASS' if not gates.get('apply') or gates.get('reconciled') == gates.get('written') else 'FAIL'}"
        )
        if gates.get("g1_reasons"):
            lines.append(f"  G1 原因：{gates['g1_reasons']}")
    tracks = report.get("tracks", {})
    if tracks:
        dist = " · ".join(f"{k}={v}" for k, v in sorted(tracks.items(), key=lambda kv: -kv[1]))
        lines.append(f"crawler_track 分布：{dist}")
    checks = report.get("selfcheck")
    if checks:
        status = "PASS" if checks.get("ok") else "FAIL"
        lines.append(f"自检：{status}（total={checks.get('total')}）")
        for c in checks.get("checks", []):
            if not c["ok"]:
                lines.append(f"  [{c['level']}] {c['name']}: {c['detail']}")
    lines.append(f"总墙钟：{report.get('wall_clock', '—')}")
    return "\n".join(lines)
