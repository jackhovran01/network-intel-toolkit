"""Traceable intelligence report exporter (Markdown, JSON, CSV bundle)."""

from __future__ import annotations

import csv
import io
import re
from typing import Any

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
) -> dict[str, Any]:
    """Render case intelligence report in ``markdown``, ``json``, or ``csv_bundle``."""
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
