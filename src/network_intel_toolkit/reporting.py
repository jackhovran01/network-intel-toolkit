"""Traceable intelligence report exporter (Markdown, JSON, CSV bundle)."""

from __future__ import annotations

import csv
import html
import io
import re
from typing import Any

import networkx as nx

_FORMULA_PREFIX_RE = re.compile(r"^[=+\-@\t\r]")
_NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _escape_csv_cell(val: Any) -> str:
    if val is None:
        return ""
    s = str(val)
    if _FORMULA_PREFIX_RE.match(s) and not _NUMERIC_RE.match(s):
        return f"'{s}"
    return s


def _csv_str(headers: list[str], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_escape_csv_cell(v) for v in row])
    return buf.getvalue()


def export_report(
    *,
    format_type: str,
    case_record: dict[str, Any],
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    candidate_links: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    verifications: list[dict[str, Any]],
    analysis_runs: list[dict[str, Any]],
    gaps: list[dict[str, Any]],
    frontier_tasks: list[dict[str, Any]],
    coverage_summary: dict[str, Any],
    stopping_evaluation: dict[str, Any],
    audit_log: list[dict[str, Any]],
    include_candidates: bool = True,
    include_full_source_list: bool = True,
    preset: str = "audit_full",
) -> dict[str, Any]:
    """Render case intelligence report in ``markdown``, ``json``, ``csv_bundle``, or ``html``.

    ``preset`` supports:
      - ``audit_full`` (default): complete traceable ledger output.
      - ``executive_brief``: concise 1-2 page decision summary (Markdown).
      - ``dossier_html``: self-contained 8-chapter HTML dossier with inline SVG.
    """
    if preset == "dossier_html" or format_type == "html":
        html_doc = _render_dossier_html(
            case_record=case_record,
            entities=entities,
            events=events,
            claims=claims,
            candidate_links=candidate_links,
            sources=sources,
            evidence=evidence,
            analysis_runs=analysis_runs,
            gaps=gaps,
            frontier_tasks=frontier_tasks,
            coverage_summary=coverage_summary,
            stopping_evaluation=stopping_evaluation,
            include_candidates=include_candidates,
            include_full_source_list=include_full_source_list,
        )
        return {"format": "html", "preset": "dossier_html", "html": html_doc}

    if preset == "executive_brief" and format_type == "markdown":
        md = _render_executive_brief(
            case_record=case_record,
            entities=entities,
            events=events,
            claims=claims,
            candidate_links=candidate_links,
            analysis_runs=analysis_runs,
            gaps=gaps,
            coverage_summary=coverage_summary,
            stopping_evaluation=stopping_evaluation,
        )
        return {"format": "markdown", "preset": "executive_brief", "markdown": md}
    entity_map = {e["entity_id"]: e for e in entities}
    event_map = {ev["event_id"]: ev for ev in events}
    source_map = {s["source_id"]: s for s in sources}
    ev_map = {e["evidence_id"]: e for e in evidence}

    def ent_label(eid: str | None) -> str:
        if not eid:
            return "-"
        if eid in entity_map:
            return f"{entity_map[eid]['canonical_name']} (`{eid}`)"
        if eid in event_map:
            return f"{event_map[eid]['title']} (`{eid}`)"
        return f"`{eid}`"

    verified = [c for c in claims if c["claim_status"] == "verified"]
    supported = [c for c in claims if c["claim_status"] == "supported"]
    historical = [c for c in claims if c["claim_status"] == "historical"]
    contradicted = [c for c in claims if c["claim_status"] == "contradicted"]
    unresolved = [c for c in claims if c["claim_status"] in {"candidate", "unresolved"}]

    if format_type == "json":
        clean_sources = []
        for s in sources:
            item = {k: v for k, v in s.items() if k not in {"text_content", "segments", "tables"}}
            clean_sources.append(item)
        payload: dict[str, Any] = {
            "case": case_record,
            "stopping_evaluation": stopping_evaluation,
            "coverage_summary": coverage_summary,
            "entities": entities,
            "events": events,
            "claims": {
                "verified": verified,
                "supported": supported,
                "historical": historical,
                "contradicted": contradicted,
                "candidate_and_unresolved": unresolved,
            },
            "evidence": evidence,
            "verifications": verifications,
            "analysis_runs": analysis_runs,
            "gaps": gaps,
            "frontier_tasks": frontier_tasks,
            "audit_log": audit_log,
        }
        if include_candidates:
            payload["candidate_links"] = candidate_links
        if include_full_source_list:
            payload["sources"] = clean_sources
        return {"format": "json", "report": payload}

    if format_type == "csv_bundle":
        bundle: dict[str, str] = {
            "entities.csv": _csv_str(
                ["entity_id", "entity_type", "canonical_name", "jurisdiction", "resolution_status", "is_core", "identifiers"],
                [
                    [e["entity_id"], e["entity_type"], e["canonical_name"], e.get("jurisdiction"), e["resolution_status"], e["is_core"], e.get("identifiers")]
                    for e in entities
                ],
            ),
            "events.csv": _csv_str(
                ["event_id", "event_type", "title", "event_date", "evidence_ids"],
                [[ev["event_id"], ev["event_type"], ev["title"], ev.get("event_date"), ",".join(ev.get("evidence_ids", []))] for ev in events],
            ),
            "claims_verified.csv": _csv_str(
                ["claim_id", "subject_entity_id", "predicate", "object_entity_id", "event_id", "role", "event_date", "independent_source_families", "evidence_ids"],
                [
                    [c["claim_id"], c["subject_entity_id"], c["predicate"], c.get("object_entity_id"), c.get("event_id"), c.get("role"), c.get("event_date"), ",".join(c.get("independent_source_families", [])), ",".join(c.get("evidence_ids", []))]
                    for c in verified
                ],
            ),
            "claims_other.csv": _csv_str(
                ["claim_id", "claim_status", "subject_entity_id", "predicate", "object_entity_id", "event_id", "evidence_ids", "counter_evidence_ids"],
                [
                    [c["claim_id"], c["claim_status"], c["subject_entity_id"], c["predicate"], c.get("object_entity_id"), c.get("event_id"), ",".join(c.get("evidence_ids", [])), ",".join(c.get("counter_evidence_ids", []))]
                    for c in (supported + historical + contradicted + unresolved)
                ],
            ),
            "evidence.csv": _csv_str(
                ["evidence_id", "source_id", "locator", "support_type", "quote_or_excerpt", "content_hash"],
                [[e["evidence_id"], e["source_id"], e["locator"], e["support_type"], e["quote_or_excerpt"], e["content_hash"]] for e in evidence],
            ),
            "gaps.csv": _csv_str(
                ["gap_id", "gap_type", "severity", "description", "target_entity_ids", "status"],
                [[g["gap_id"], g["gap_type"], g["severity"], g["description"], ",".join(g.get("target_entity_ids", [])), g["status"]] for g in gaps],
            ),
            "frontier_tasks.csv": _csv_str(
                ["frontier_task_id", "round_id", "priority_score", "status", "trigger_type", "target_entity_ids"],
                [
                    [t["frontier_task_id"], t.get("round_id"), t.get("priority_score"), t.get("status"), t.get("trigger", {}).get("type"), ",".join(t.get("target_entity_ids", []))]
                    for t in frontier_tasks
                ],
            ),
        }
        if include_candidates:
            bundle["candidate_links.csv"] = _csv_str(
                ["candidate_id", "source_entity_id", "target_entity_id", "candidate_relation_types", "algorithm_scores", "status"],
                [
                    [cl["candidate_id"], cl["source_entity_id"], cl["target_entity_id"], ",".join(cl.get("candidate_relation_types", [])), cl.get("algorithm_scores"), cl["status"]]
                    for cl in candidate_links
                ],
            )
        if include_full_source_list:
            bundle["sources.csv"] = _csv_str(
                ["source_id", "url", "title", "publisher", "source_class", "reliability_class", "source_family_id", "access_status", "published_at", "content_hash"],
                [
                    [s["source_id"], s["url"], s.get("title"), s.get("publisher"), s.get("source_class"), s.get("reliability_class"), s.get("source_family_id"), s.get("access_status"), s.get("published_at"), s.get("content_hash")]
                    for s in sources
                ],
            )
        return {"format": "csv_bundle", "files": bundle}

    # Markdown report
    lines: list[str] = [
        f"# 情报检索报告：{case_record['core_name']}（`{case_record['case_id']}`）",
        "",
        "## 1. 研究范围与核心节点",
        f"- **固定核心节点**：{case_record['core_name']}（`{case_record['core_entity_id']}`, 类型：`{case_record['core_type']}`）",
        f"- **研究目标**：{case_record['research_objective']}",
        f"- **司法辖区**：{case_record.get('jurisdiction') or '未限定'}",
        f"- **时间范围**：{(case_record.get('time_range') or {}).get('from', '未限')} ~ {(case_record.get('time_range') or {}).get('to', '未限')}",
        f"- **当前轮次 / 上限**：{case_record['current_round']} / {case_record['max_rounds']}",
        f"- **工具预算使用**：{case_record['tool_calls_used']} / {case_record['tool_call_budget']}",
        f"- **停止评估**：{'建议停止' if stopping_evaluation.get('should_stop') else '可继续迭代'}"
        + (f"（原因：{'; '.join(stopping_evaluation.get('stop_reasons', []))}）" if stopping_evaluation.get("stop_reasons") else ""),
        "",
        "> 边界声明：本报告仅基于当前已采集且合法可访问的公开/授权资料生成，不声称已检索全部互联网。算法分数仅用于任务优先级排序，不代表关系存在概率；信息缺口不代表必然存在隐藏主体或秘密交易。",
        "",
        "## 2. 已核验发现（Fact Graph：`verified`）",
    ]
    if not verified:
        lines.append("_暂无达到 verified 标准的事实关系。_")
    else:
        for c in verified:
            target = ent_label(c.get("object_entity_id") or c.get("event_id"))
            role_txt = f" [角色: {c['role']}]" if c.get("role") else ""
            lines.append(
                f"- **`{c['claim_id']}`** {ent_label(c['subject_entity_id'])} —`{c['predicate']}`→ {target}{role_txt} "
                f"| 日期：{c.get('event_date') or c.get('valid_from') or '未知'} "
                f"| 独立来源家族：{len(c.get('independent_source_families', []))}（`{', '.join(c.get('independent_source_families', []))}`）"
            )
            for eid in c.get("evidence_ids", []):
                ev = ev_map.get(eid)
                if ev:
                    src = source_map.get(ev["source_id"], {})
                    lines.append(
                        f"  - 证据 `{eid}`（来源 `{ev['source_id']}` / {src.get('title') or src.get('url', '')} / `{ev['locator']}`）：「{ev['quote_or_excerpt'][:160]}」"
                    )

    lines.extend(["", "## 3. 初步支持但未充分独立核验（Provisional Graph：`supported`）"])
    if not supported:
        lines.append("_无。_")
    else:
        for c in supported:
            target = ent_label(c.get("object_entity_id") or c.get("event_id"))
            lines.append(
                f"- **`{c['claim_id']}`** {ent_label(c['subject_entity_id'])} —`{c['predicate']}`→ {target} "
                f"| 独立来源家族：{len(c.get('independent_source_families', []))} | 证据：`{', '.join(c.get('evidence_ids', []))}`"
            )

    if include_candidates:
        lines.extend(["", "## 4. 候选关联（Candidate Graph，严禁作为事实引用）"])
        if not candidate_links and not unresolved:
            lines.append("_无。_")
        for cl in candidate_links:
            lines.append(
                f"- **`{cl['candidate_id']}`** {ent_label(cl['source_entity_id'])} ⋯ {ent_label(cl['target_entity_id'])} "
                f"| 得分：{cl.get('algorithm_scores')} | 路径：{cl.get('triggering_paths')} | 状态：`{cl['status']}`"
            )
        for c in unresolved:
            target = ent_label(c.get("object_entity_id") or c.get("event_id"))
            lines.append(
                f"- **`{c['claim_id']}`**（`{c['claim_status']}`）{ent_label(c['subject_entity_id'])} —`{c['predicate']}`→ {target} "
                f"| 证据：`{', '.join(c.get('evidence_ids', []))}`"
            )

    lines.extend(["", "## 5. 已否定 / 历史记录（`contradicted` / `historical`）"])
    if not contradicted and not historical:
        lines.append("_无。_")
    for c in contradicted:
        target = ent_label(c.get("object_entity_id") or c.get("event_id"))
        lines.append(
            f"- **已反驳 `{c['claim_id']}`** {ent_label(c['subject_entity_id'])} —`{c['predicate']}`→ {target} "
            f"| 反证：`{', '.join(c.get('counter_evidence_ids', []))}`"
        )
    for c in historical:
        target = ent_label(c.get("object_entity_id") or c.get("event_id"))
        lines.append(
            f"- **历史 `{c['claim_id']}`** {ent_label(c['subject_entity_id'])} —`{c['predicate']}`→ {target} "
            f"| 有效期：{c.get('valid_from') or '?'} ~ {c.get('valid_to') or '?'}"
        )

    lines.extend(["", "## 6. 图结构分析摘要"])
    if not analysis_runs:
        lines.append("_尚未运行图分析。_")
    else:
        latest = analysis_runs[-1]
        proj = latest.get("projection", {})
        lines.extend(
            [
                f"- 最新分析批次：`{latest['analysis_run_id']}`（可靠度：**{latest['reliability']}**）",
                f"- 投影范围：关系 `{proj.get('projection_relation_types')}` | 状态 `{proj.get('edge_statuses')}` | 方向 `{proj.get('direction')}` | 节点 {proj.get('node_count')} / 边 {proj.get('edge_count')}",
                f"- 算法列表：`{', '.join(latest.get('algorithms', []))}`",
            ]
        )
        res = latest.get("results", {})
        if res.get("articulation_points"):
            lines.append(f"- 割点：{', '.join(ent_label(a['entity_id']) for a in res['articulation_points'])}")
        if res.get("bridges"):
            lines.append(f"- 桥边数量：{len(res['bridges'])}")
        if latest.get("co_participation_hints"):
            lines.append(f"- 共同参与事件线索（非直接合作关系）：{len(latest['co_participation_hints'])} 对")
        if latest.get("limitations"):
            for lim in latest["limitations"]:
                lines.append(f"  - 限制：{lim}")

    lines.extend(["", "## 7. 来源覆盖矩阵与不可访问范围"])
    lines.append(f"- 已覆盖来源类别：`{', '.join(coverage_summary.get('covered_classes', [])) or '无'}`")
    lines.append(f"- 未覆盖来源类别：`{', '.join(coverage_summary.get('uncovered_classes', [])) or '无'}`")
    lines.append(f"- 访问状态统计：`{coverage_summary.get('access_status_counts', {})}`")
    lines.append(f"- 来源可靠度分布：`{coverage_summary.get('reliability_counts', {})}`")

    if include_full_source_list and sources:
        lines.extend(["", "| Source ID | 类型 | 可靠度 | 家族 ID | 访问状态 | 发布时间 | 标题 |", "|---|---|---|---|---|---|---|"])
        for s in sources:
            lines.append(
                f"| `{s['source_id']}` | `{s.get('source_class') or '-'}` | `{s.get('reliability_class')}` "
                f"| `{s.get('source_family_id') or '-'}` | `{s.get('access_status')}` | `{s.get('published_at') or '-'}` "
                f"| {(s.get('title') or s['url']).replace('|', '/')} |"
            )

    lines.extend(["", "## 8. 未解决的信息缺口（仅描述已采集数据集）"])
    if not gaps:
        lines.append("_无。_")
    for g in gaps:
        lines.append(f"- **`{g['gap_id']}`**（`{g['gap_type']}`, 严重度 {g['severity']}）：{g['description']}")

    lines.extend(["", "## 9. 下一轮推荐任务"])
    pending = [t for t in frontier_tasks if t.get("status") == "pending"]
    if not pending:
        lines.append("_无待执行前沿任务。_")
    for t in pending:
        trig = t.get("trigger", {})
        lines.append(
            f"- **`{t['frontier_task_id']}`**（优先级 {t.get('priority_score')}, 触发：`{trig.get('type')}` / `{trig.get('algorithm')}`）：{trig.get('reason')}"
        )

    lines.extend(["", "## 10. 审计与重放索引", f"- 累计记录审计事件：{len(audit_log)} 条"])
    return {"format": "markdown", "markdown": "\n".join(lines)}


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _render_executive_brief(
    *,
    case_record: dict[str, Any],
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    candidate_links: list[dict[str, Any]],
    analysis_runs: list[dict[str, Any]],
    gaps: list[dict[str, Any]],
    coverage_summary: dict[str, Any],
    stopping_evaluation: dict[str, Any],
) -> str:
    ent_map = {e["entity_id"]: (e.get("short_name") or e["canonical_name"]) for e in entities}
    by_status = {st: [c for c in claims if c["claim_status"] == st] for st in ("verified", "supported", "historical", "contradicted", "candidate", "unresolved")}
    lines = [
        f"# 执行摘要：{case_record['core_name']}（`{case_record['case_id']}`）",
        "",
        f"> 研究目标：{case_record['research_objective']}",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 唯一来源 / 一手权威 | {coverage_summary.get('total_sources', 0)} / {coverage_summary.get('reliability_counts', {}).get('official_primary', 0)} |",
        f"| 实体 / 事件 / 声明 | {len(entities)} / {len(events)} / {len(claims)} |",
        f"| 已核验 / 初步支持 / 历史 | {len(by_status['verified'])} / {len(by_status['supported'])} / {len(by_status['historical'])} |",
        f"| 已证伪 / 待裁决候选 | {len(by_status['contradicted'])} / {len(candidate_links)} |",
        f"| 停止建议 | {'建议停止' if stopping_evaluation.get('should_stop') else '可继续迭代'} |",
        "",
        "## 核心已核验发现（Top 12）",
    ]
    for c in by_status["verified"][:12]:
        s = ent_map.get(c["subject_entity_id"], c["subject_entity_id"])
        t = ent_map.get(c.get("object_entity_id") or c.get("event_id") or "", "-")
        val_txt = f" ({c['numeric_value']}{c.get('unit') or ''})" if c.get("numeric_value") is not None else ""
        lines.append(f"- `{c['claim_id']}` **{s}** —`{c['predicate']}`→ **{t}**{val_txt}")
    if analysis_runs:
        latest = analysis_runs[-1]
        norm_bc = ((latest.get("results_normalized") or {}).get("betweenness") or {}).get("top_k") or []
        if norm_bc:
            lines.extend(["", "## 关键枢纽节点（Betweenness Top 6）"])
            for item in norm_bc[:6]:
                lines.append(f"- **{ent_map.get(item['entity_id'], item['label'])}**：`{item['score']:.4f}`")
    if candidate_links:
        lines.extend(["", "## 待核冲突与候选关联"])
        for cl in candidate_links[:8]:
            qs = "; ".join(cl.get("search_questions") or [])
            lines.append(f"- `{cl['candidate_id']}` ({cl['status']})：{qs[:160]}")
    if gaps:
        lines.extend(["", "## 优先信息缺口（Top 5）"])
        for g in sorted(gaps, key=lambda x: -float(x.get("severity", 0)))[:5]:
            lines.append(f"- `{g['gap_id']}`（严重度 {g['severity']}）：{g['description']}")
    return "\n".join(lines)


def _render_topology_svg(
    *,
    core_id: str,
    entities: list[dict[str, Any]],
    claims: list[dict[str, Any]],
) -> str:
    ent_map = {e["entity_id"]: (e.get("short_name") or e["canonical_name"]) for e in entities}
    G = nx.Graph()
    for c in claims:
        if c["claim_status"] in {"verified", "supported", "historical"} and c.get("object_entity_id"):
            G.add_edge(c["subject_entity_id"], c["object_entity_id"])
    if core_id not in G:
        G.add_node(core_id)
    neighbors = sorted(
        (n for n in G.neighbors(core_id) if n != core_id),
        key=lambda n: (-G.degree(n), n),
    )[:10]
    cx, cy, radius = 440, 155, 112
    import math

    parts = [
        '<svg viewBox="0 0 880 310" width="100%" role="img" aria-label="核心实体一跳拓扑图">',
        '<rect x="0" y="0" width="880" height="310" fill="#fbfdfe" rx="4"/>',
    ]
    coords: dict[str, tuple[float, float]] = {core_id: (cx, cy)}
    for i, nid in enumerate(neighbors):
        ang = (2 * math.pi * i / max(1, len(neighbors))) - math.pi / 2
        coords[nid] = (cx + radius * 1.95 * math.cos(ang), cy + radius * math.sin(ang))
    for nid in neighbors:
        x2, y2 = coords[nid]
        parts.append(f'<line x1="{cx}" y1="{cy}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#7ea2b5" stroke-width="1.5"/>')
    for nid in neighbors:
        x2, y2 = coords[nid]
        lbl = _esc((ent_map.get(nid, nid))[:14])
        parts.append(f'<rect x="{x2 - 68:.1f}" y="{y2 - 14:.1f}" width="136" height="28" rx="5" fill="#e8f3f7" stroke="#176b87" stroke-width="1.2"/>')
        parts.append(f'<text x="{x2:.1f}" y="{y2 + 4:.1f}" text-anchor="middle" font-size="11" fill="#133f52">{lbl}</text>')
    core_lbl = _esc((ent_map.get(core_id, core_id))[:18])
    parts.append(f'<rect x="{cx - 96}" y="{cy - 22}" width="192" height="44" rx="8" fill="#176b87" stroke="#0d485c" stroke-width="2"/>')
    parts.append(f'<text x="{cx}" y="{cy + 5}" text-anchor="middle" font-size="13" font-weight="700" fill="#fff">{core_lbl}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def _render_dossier_html(
    *,
    case_record: dict[str, Any],
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    candidate_links: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    analysis_runs: list[dict[str, Any]],
    gaps: list[dict[str, Any]],
    frontier_tasks: list[dict[str, Any]],
    coverage_summary: dict[str, Any],
    stopping_evaluation: dict[str, Any],
    include_candidates: bool = True,
    include_full_source_list: bool = True,
) -> str:
    """Generate a self-contained, responsive, print-ready 8-chapter HTML intelligence dossier."""
    ent_map = {e["entity_id"]: e for e in entities}
    evt_map = {ev["event_id"]: ev for ev in events}

    def lbl(eid: str | None) -> str:
        if not eid:
            return "-"
        if eid in ent_map:
            return ent_map[eid].get("short_name") or ent_map[eid]["canonical_name"]
        if eid in evt_map:
            return evt_map[eid]["title"]
        return eid

    verified = [c for c in claims if c["claim_status"] == "verified"]
    supported = [c for c in claims if c["claim_status"] == "supported"]
    historical = [c for c in claims if c["claim_status"] == "historical"]
    contradicted = [c for c in claims if c["claim_status"] == "contradicted"]
    unresolved = [c for c in claims if c["claim_status"] in {"candidate", "unresolved"}]
    official_n = coverage_summary.get("reliability_counts", {}).get("official_primary", 0)

    def _claim_rows(items: list[dict[str, Any]], badge_cls: str, badge_txt: str) -> str:
        if not items:
            return '<tr><td colspan="5"><em>无记录。</em></td></tr>'
        out = []
        for c in items:
            num_txt = ""
            if c.get("numeric_value") is not None:
                num_txt = f"{c['numeric_value']}{_esc(c.get('unit') or '')} {_esc(c.get('currency') or '')}".strip()
                if c.get("direction_note"):
                    num_txt += f"（{_esc(c['direction_note'])}）"
            note_html = f'<br><span class="small">{_esc(c["notes"])}</span>' if c.get("notes") else ""
            date_txt = _esc(c.get("event_date") or c.get("valid_from") or "-")
            num_sep = f" ｜ {num_txt}" if num_txt else ""
            out.append(
                "<tr>"
                f'<td><code>{_esc(c["claim_id"])}</code><br><span class="tag {badge_cls}">{_esc(badge_txt)}</span></td>'
                f"<td>{_esc(lbl(c['subject_entity_id']))}</td>"
                f"<td><code>{_esc(c['predicate'])}</code></td>"
                f"<td>{_esc(lbl(c.get('object_entity_id') or c.get('event_id')))}</td>"
                f"<td>{date_txt}{num_sep}{note_html}</td>"
                "</tr>"
            )
        return "\n".join(out)

    # Centrality table from latest analysis run if available
    centrality_html = "<p class=\"small\">尚未运行图算法分析。</p>"
    if analysis_runs:
        latest = analysis_runs[-1]
        norm = latest.get("results_normalized") or {}
        bc_top = (norm.get("betweenness") or {}).get("top_k") or []
        pr_top = (norm.get("pagerank") or {}).get("top_k") or []
        if bc_top or pr_top:
            rows = []
            max_len = max(len(bc_top[:10]), len(pr_top[:10]))
            for i in range(max_len):
                b = bc_top[i] if i < len(bc_top) else None
                p = pr_top[i] if i < len(pr_top) else None
                b_sc = f"{b['score']:.4f}" if b else "-"
                p_sc = f"{p['score']:.4f}" if p else "-"
                rows.append(
                    "<tr>"
                    f"<td>{i + 1}</td>"
                    f"<td>{_esc(lbl(b['entity_id'])) if b else '-'}</td>"
                    f"<td>{b_sc}</td>"
                    f"<td>{_esc(lbl(p['entity_id'])) if p else '-'}</td>"
                    f"<td>{p_sc}</td>"
                    "</tr>"
                )
            centrality_html = (
                "<table><thead><tr><th>#</th><th>Betweenness 节点</th><th>得分</th>"
                "<th>PageRank 节点</th><th>得分</th></tr></thead><tbody>"
                + "\n".join(rows) + "</tbody></table>"
            )

    # Sources rows
    src_rows = "\n".join(
        "<tr>"
        f"<td><code>{_esc(s['source_id'])}</code></td>"
        f"<td><span class=\"tag {'green' if s.get('reliability_class') == 'official_primary' else ''}\">{_esc(s.get('reliability_class'))}</span></td>"
        f"<td>{_esc(s.get('source_class') or '-')}</td>"
        f"<td>{_esc(s.get('published_at') or '-')}</td>"
        f"<td><a href=\"{_esc(s['url'])}\" target=\"_blank\">{_esc((s.get('title') or s['url'])[:90])}</a></td>"
        "</tr>"
        for s in (sources if include_full_source_list else sources[:30])
    ) or '<tr><td colspan="5"><em>暂无来源记录。</em></td></tr>'

    cand_rows = "\n".join(
        "<tr>"
        f"<td><code>{_esc(cl['candidate_id'])}</code></td>"
        f"<td>{_esc(lbl(cl['source_entity_id']))} ⋯ {_esc(lbl(cl['target_entity_id']))}</td>"
        f"<td><span class=\"tag warn\">{_esc(cl['status'])}</span></td>"
        f"<td>{_esc('; '.join(cl.get('search_questions') or []))}</td>"
        "</tr>"
        for cl in (candidate_links if include_candidates else [])
    ) or '<tr><td colspan="4"><em>无待核候选。</em></td></tr>'

    gap_rows = "\n".join(
        f"<li><b><code>{_esc(g['gap_id'])}</code></b>（{_esc(g['gap_type'])}，严重度 {_esc(g['severity'])}）：{_esc(g['description'])}</li>"
        for g in sorted(gaps, key=lambda x: -float(x.get("severity", 0)))[:15]
    ) or "<li><em>当前无未解决信息缺口。</em></li>"

    evt_rows = "\n".join(
        f"<tr><td>{_esc(ev.get('event_date') or '-')}</td><td><code>{_esc(ev['event_type'])}</code></td><td>{_esc(ev['title'])}</td></tr>"
        for ev in sorted(events, key=lambda x: str(x.get("event_date") or ""))
    ) or '<tr><td colspan="3"><em>无事件记录。</em></td></tr>'

    pending_tasks = [t for t in frontier_tasks if t.get("status") == "pending"][:10]
    task_rows = "\n".join(
        f"<li><code>{_esc(t['frontier_task_id'])}</code>（优先级 {_esc(t.get('priority_score'))}）：{_esc((t.get('trigger') or {}).get('reason') or '')}</li>"
        for t in pending_tasks
    ) or "<li><em>无待执行任务。</em></li>"

    svg = _render_topology_svg(core_id=case_record["core_entity_id"], entities=entities, claims=claims)
    stop_txt = "建议停止" if stopping_evaluation.get("should_stop") else "可继续迭代"
    core_name = _esc(case_record["core_name"])
    cid = _esc(case_record["case_id"])

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{core_name}｜情报图谱8章报告（{cid}）</title>
<style>
:root{{--ink:#17212b;--sub:#526170;--muted:#758291;--line:#dce3e9;--panel:#f5f8fa;--accent:#176b87;--accent2:#dceff4;--warn:#946316;--warnbg:#fff6e6;--red:#9c3d36;--redbg:#fff0ee;--green:#276749;--greenbg:#edf7f0}}
*{{box-sizing:border-box}}body{{margin:0;background:#edf1f4;color:var(--ink);font-family:"Microsoft YaHei","PingFang SC",Arial,sans-serif;line-height:1.68;font-size:14px}}
main{{max-width:1100px;margin:24px auto;background:#fff;box-shadow:0 10px 38px rgba(20,40,60,.08);padding:46px 56px 60px}}
header{{border-bottom:3px solid var(--accent);padding-bottom:20px;margin-bottom:24px}}.eyebrow{{font-size:11px;letter-spacing:2px;color:var(--accent);font-weight:700}}
h1{{font-size:29px;margin:8px 0;color:#12202c}}h2{{font-size:20px;margin:34px 0 12px;padding-bottom:7px;border-bottom:2px solid var(--line);color:#16394a}}
table{{width:100%;border-collapse:collapse;font-size:12.4px;margin:12px 0 18px}}th{{background:#e8f1f5;color:#173c4d;text-align:left;padding:8px 10px;border:1px solid #d3dfe5}}
td{{padding:7px 10px;border:1px solid #dfe6ea;vertical-align:top}}tr:nth-child(even) td{{background:#fafcfd}}
.metric-grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:14px 0}}.metric-card{{border:1px solid var(--line);border-top:3px solid var(--accent);padding:12px 14px;background:#fbfdfe}}
.metric{{font-size:22px;font-weight:800;color:var(--accent)}}.small{{font-size:11.5px;color:var(--muted)}}
.panel{{padding:14px 17px;border-left:4px solid var(--accent);background:var(--panel);margin:14px 0}}.warn{{border-left-color:#c18a2e;background:var(--warnbg)}}
.tag{{display:inline-block;border-radius:4px;background:var(--accent2);color:#14536a;padding:1px 6px;font-size:10.5px;font-weight:600}}
.tag.green{{background:var(--greenbg);color:var(--green)}}.tag.warn{{background:var(--warnbg);color:var(--warn)}}.tag.red{{background:var(--redbg);color:var(--red)}}
.toc{{display:grid;grid-template-columns:1fr 1fr;gap:6px 20px;padding:14px 18px;background:#f7fafb;border:1px solid var(--line);margin:16px 0}}
.toc a{{color:#20566b;text-decoration:none;font-size:13px}}.svg-wrap{{margin:16px 0;padding:12px;border:1px solid var(--line);background:#fbfdfe}}
.footer{{border-top:1px solid var(--line);margin-top:34px;padding-top:12px;color:var(--muted);font-size:11.5px}}
@media(max-width:780px){{main{{margin:0;padding:22px 16px}}.metric-grid,.toc{{grid-template-columns:1fr}}}}
@media print{{body{{background:#fff}}main{{box-shadow:none;margin:0;padding:0}}h2{{break-after:avoid}}tr{{break-inside:avoid}}}}
</style>
</head>
<body>
<main>
<header>
  <div class="eyebrow">NETWORK INTELLIGENCE TOOLKIT v0.2.0 · 8-CHAPTER DOSSIER</div>
  <h1>{core_name}：情报图谱与核验报告</h1>
  <p class="small">案件编号：<code>{cid}</code>　｜　轮次：{case_record['current_round']} / {case_record['max_rounds']}　｜　状态：{stop_txt}　｜　研究目标：{_esc(case_record['research_objective'])}</p>
</header>
<nav class="toc">
  <a href="#s1">01｜执行结论与核心拓扑</a><a href="#s2">02｜已核验事实（verified）</a>
  <a href="#s3">03｜初步支持声明（supported）</a><a href="#s4">04｜图结构中心性与事件轴</a>
  <a href="#s5">05｜历史沿革与已证伪项</a><a href="#s6">06｜待裁决候选与冲突</a>
  <a href="#s7">07｜信息缺口与下轮行动</a><a href="#s8">08｜来源覆盖与核验索引</a>
</nav>
<h2 id="s1">01｜执行结论与核心拓扑</h2>
<div class="metric-grid">
  <div class="metric-card"><div class="metric">{len(sources)}</div><span class="small">唯一来源（一手权威 {official_n}）</span></div>
  <div class="metric-card"><div class="metric">{len(entities)} / {len(events)}</div><span class="small">实体节点 / 关键事件</span></div>
  <div class="metric-card"><div class="metric">{len(verified)} / {len(supported)}</div><span class="small">已核验 / 初步支持</span></div>
  <div class="metric-card"><div class="metric">{len(contradicted)} / {len(candidate_links)}</div><span class="small">已证伪 / 待裁决冲突</span></div>
</div>
<div class="svg-wrap">{svg}</div>
<div class="panel warn"><b>边界声明：</b>本报告仅基于当前已采集且合法可访问的公开/授权资料自动生成；算法中心性仅用于优先级排序，不代表关系存在概率；待核候选严禁作为既定事实引用。</div>
<h2 id="s2">02｜已核验事实（verified）</h2>
<table><thead><tr><th>编号/状态</th><th>主体</th><th>谓词</th><th>客体/事件</th><th>日期/口径/备注</th></tr></thead><tbody>{_claim_rows(verified, "green", "verified")}</tbody></table>
<h2 id="s3">03｜初步支持声明（supported）</h2>
<table><thead><tr><th>编号/状态</th><th>主体</th><th>谓词</th><th>客体/事件</th><th>日期/口径/备注</th></tr></thead><tbody>{_claim_rows(supported, "", "supported")}</tbody></table>
<h2 id="s4">04｜图结构中心性与事件轴</h2>
{centrality_html}
<table><thead><tr><th>日期</th><th>事件类型</th><th>事件标题</th></tr></thead><tbody>{evt_rows}</tbody></table>
<h2 id="s5">05｜历史沿革与已证伪项</h2>
<table><thead><tr><th>编号/状态</th><th>主体</th><th>谓词</th><th>客体/事件</th><th>日期/口径/备注</th></tr></thead><tbody>{_claim_rows(historical, "warn", "historical")}{_claim_rows(contradicted, "red", "contradicted")}</tbody></table>
<h2 id="s6">06｜待裁决候选与冲突</h2>
<table><thead><tr><th>候选编号</th><th>关联主体</th><th>状态</th><th>待核问题</th></tr></thead><tbody>{cand_rows}</tbody></table>
<h2 id="s7">07｜信息缺口与下轮行动</h2>
<ul>{gap_rows}</ul>
<div class="panel"><b>下轮推荐任务：</b><ul>{task_rows}</ul></div>
<h2 id="s8">08｜来源覆盖与核验索引</h2>
<p class="small">已覆盖类别：{_esc(', '.join(coverage_summary.get('covered_classes', [])) or '无')} ｜ 未覆盖：{_esc(', '.join(coverage_summary.get('uncovered_classes', [])) or '无')} ｜ 证据记录数：{len(evidence)}</p>
<table><thead><tr><th>Source ID</th><th>可靠度</th><th>类别</th><th>发布日期</th><th>标题/链接</th></tr></thead><tbody>{src_rows}</tbody></table>
<div class="footer">由 <b>Network Intelligence Toolkit v0.2.0</b> 自动导出（严格区分 verified / supported / historical / contradicted / candidate）。本文件不构成审计、法律或投资建议。</div>
</main>
</body>
</html>"""
