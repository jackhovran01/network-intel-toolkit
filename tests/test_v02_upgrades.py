"""Tests for v0.2.0 upgrades: predicates, normalized metrics, ops, conflicts, lint, presets, migrations."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from network_intel_toolkit import (
    PREDICATE_GROUPS,
    STANDARD_PREDICATES,
    TOOL_VERSION,
    NetworkIntelToolkit,
    find_evidence_snippet,
    top_nodes,
)
from network_intel_toolkit.cli import main as cli_main
from network_intel_toolkit.graph_engine import run_graph_algorithms
from network_intel_toolkit.security import assign_source_family_id, canonicalize_url
from network_intel_toolkit.storage import SQLiteLedger


def _seed_case_with_issues(tk: NetworkIntelToolkit) -> tuple[str, str]:
    c_res = tk.call_tool(
        "create_research_case",
        {
            "core_name": "Alpha Photonics",
            "core_type": "company",
            "research_objective": "Test v0.2.0 lifecycle, lint, conflict detection, and dossier export",
        },
    )
    case_id = c_res["case_id"]
    core_id = c_res["data"]["core_entity_id"]

    # Add two sources with clean URLs
    tk.ledger.upsert_source(
        case_id,
        {
            "source_id": "SRC-1",
            "url": "https://reg.example/entity/1?id=101",
            "canonical_url": canonicalize_url("https://reg.example/entity/1?id=101"),
            "title": "Official Filing <script>alert(1)</script>",
            "publisher": "Official Registry",
            "source_class": "official_registry",
            "reliability_class": "official_primary",
            "source_family_id": "FAM-REG",
            "access_status": "public",
            "text_content": "Holder A holds 90% of Fund X.",
        },
    )
    tk.ledger.upsert_source(
        case_id,
        {
            "source_id": "SRC-2",
            "url": "https://news.example/article/2",
            "canonical_url": canonicalize_url("https://news.example/article/2"),
            "title": "Independent Report",
            "publisher": "News Daily",
            "source_class": "news",
            "reliability_class": "independent_media",
            "source_family_id": "FAM-NEWS",
            "access_status": "public",
            "text_content": "Holder A holds 40% of Fund X.",
        },
    )
    tk.ledger.upsert_evidence(
        case_id,
        {
            "evidence_id": "EVI-1",
            "source_id": "SRC-1",
            "quote_or_excerpt": "Holder A holds 90% of Fund X.",
            "locator": "p:1",
            "support_type": "supports",
            "extraction_method": "test",
            "extraction_agent": "pytest",
            "content_hash": "hash1",
        },
    )
    tk.ledger.upsert_evidence(
        case_id,
        {
            "evidence_id": "EVI-2",
            "source_id": "SRC-2",
            "quote_or_excerpt": "Holder A holds 40% of Fund X.",
            "locator": "p:1",
            "support_type": "supports",
            "extraction_method": "test",
            "extraction_agent": "pytest",
            "content_hash": "hash2",
        },
    )

    # Entities with: duplicate base name + volatile parenthetical + isolated component + shared identifier
    ents = [
        {
            "entity_id": "ENT-FUND-X",
            "entity_type": "institution",
            "canonical_name": "Fund X",
            "short_name": "Fund X",
            "resolution_status": "confirmed",
            "identifiers": [{"type": "AMAC", "value": "P10001", "jurisdiction": "CN"}],
        },
        {
            "entity_id": "ENT-HOLDER-A",
            "entity_type": "person",
            "canonical_name": "Holder A（持股90%）",
            "short_name": "Holder A",
            "display_note": "90% per 2022 registry vs 40% per 2026 report",
            "role_tags": ["gp", "founder"],
            "resolution_status": "confirmed",
        },
        {
            "entity_id": "ENT-HOLDER-A-DUP",
            "entity_type": "person",
            "canonical_name": "Holder A",
            "resolution_status": "confirmed",
        },
        {
            "entity_id": "ENT-OLD-SUB",
            "entity_type": "company",
            "canonical_name": "Old Sub",
            "resolution_status": "confirmed",
        },
    ]
    tk.call_tool("commit_graph_updates", {"case_id": case_id, "entity_records": ents, "idempotency_key": "seed-ent"})

    # Claims: one link to core, one numeric divergence (90% vs 40%), one isolated pair (DUP -- OLD-SUB)
    claims = [
        {
            "claim_id": "CLM-CORE-FUND",
            "subject_entity_id": "ENT-FUND-X",
            "predicate": "INVESTED_IN",
            "object_entity_id": core_id,
            "claim_status": "verified",
            "evidence_ids": ["EVI-1", "EVI-2"],
            "numeric_value": 12.5,
            "unit": "%",
            "source_claim_type": "filing",
        },
        {
            "claim_id": "CLM-OWN-90",
            "subject_entity_id": "ENT-HOLDER-A",
            "predicate": "OWNS",
            "object_entity_id": "ENT-FUND-X",
            "claim_status": "verified",
            "evidence_ids": ["EVI-1"],
            "numeric_value": 90.0,
            "unit": "%",
            "source_claim_type": "registry",
            "notes": "2022 registry snapshot",
        },
        {
            "claim_id": "CLM-OWN-40",
            "subject_entity_id": "ENT-HOLDER-A",
            "predicate": "OWNS",
            "object_entity_id": "ENT-FUND-X",
            "claim_status": "supported",
            "evidence_ids": ["EVI-2"],
            "numeric_value": 40.0,
            "unit": "%",
            "source_claim_type": "media_secondary",
            "notes": "2026 media report",
        },
        {
            "claim_id": "CLM-ISO-LINK",
            "subject_entity_id": "ENT-HOLDER-A-DUP",
            "predicate": "DIRECTOR_OF",
            "object_entity_id": "ENT-OLD-SUB",
            "claim_status": "historical",
            "valid_from": "2015-01-01",
            "valid_to": "2018-01-01",
            "evidence_ids": ["EVI-1"],
        },
    ]
    tk.call_tool("commit_graph_updates", {"case_id": case_id, "claim_records": claims, "idempotency_key": "seed-clm"})
    return case_id, core_id


def test_version_and_expanded_predicates() -> None:
    assert TOOL_VERSION == "0.2.0"
    assert len(STANDARD_PREDICATES) >= 28
    for p in ("SPOUSE_OF", "MANAGES_FUND", "GP_OF", "LP_OF", "AUDITED_BY", "COMPETES_WITH", "LOANED_TO", "SHARES_CONTACT_WITH"):
        assert p in STANDARD_PREDICATES
    assert "family" in PREDICATE_GROUPS and "SPOUSE_OF" in PREDICATE_GROUPS["family"]


def test_url_canonicalization_and_title_snippet_search() -> None:
    u1 = "https://example.com/report?stockid=300862&id=123&t=99999&scm=abc&vt=4#frag"
    u2 = "https://example.com/report?id=123&stockid=300862"
    u3 = "https://example.com/report?id=456&stockid=300862"
    assert canonicalize_url(u1) == canonicalize_url(u2)
    assert canonicalize_url(u2) != canonicalize_url(u3)

    # Title-only needle must succeed (fixes R7 needle-in-title miss)
    hit = find_evidence_snippet(title="投资时报：中际旭创17.47亿入股中石科技", content="正文只谈液冷合资项目。", needle="17.47亿入股中石科技")
    assert hit is not None and hit["field"] == "title"
    assert find_evidence_snippet(title="A", content="B", needle="MISSING") is None


def test_repost_attribution_clustering() -> None:
    text_a = "来源：C114通信网 光无源器件厂商迈时光电启动IPO辅导，2026年完成20亿元Pre-IPO融资并推进薄膜滤光片产线扩张。"
    text_b = "转载自：C114通信网 今日行业快讯：光无源器件厂商迈时光电启动IPO辅导，2026年完成20亿元Pre-IPO融资并推进产线扩张。"
    fam1, _ = assign_source_family_id(
        url="https://site-a.example/news/1", title="新闻A", text=text_a, publisher="SiteA", existing_sources=[]
    )
    fam2, reason = assign_source_family_id(
        url="https://site-b.example/news/2",
        title="新闻B",
        text=text_b,
        publisher="SiteB",
        existing_sources=[{"url": "https://site-a.example/news/1", "title": "新闻A", "text_content": text_a, "source_family_id": fam1}],
    )
    assert fam1 == fam2
    assert "repost_attribution" in reason or "similarity" in reason


def test_normalized_graph_results_and_top_nodes() -> None:
    tk = NetworkIntelToolkit(db_path=":memory:", allow_live_fetch=False)
    try:
        case_id, core_id = _seed_case_with_issues(tk)
        out = run_graph_algorithms(
            entities=tk.ledger.list_entities(case_id),
            events=tk.ledger.list_events(case_id),
            claims=tk.ledger.list_claims(case_id),
            algorithms=["betweenness", "pagerank", "degree"],
            seed_entity_ids=[core_id],
            edge_statuses=["verified", "supported", "historical"],
            direction="undirected",
        )
        assert "results_normalized" in out
        for metric in ("betweenness", "pagerank", "degree"):
            block = out["results_normalized"][metric]
            assert "scores" in block and "top_k" in block and isinstance(block["scores"], dict)
        ranked = top_nodes(out, "betweenness", limit=3, entity_map={e["entity_id"]: e for e in tk.ledger.list_entities(case_id)})
        assert ranked and ranked[0]["entity_id"] == "ENT-FUND-X"
    finally:
        tk.close()


def test_lint_merge_conflict_fork_diff_and_presets(tmp_path: Path) -> None:
    db = tmp_path / "case.db"
    tk = NetworkIntelToolkit(db_path=db, allow_live_fetch=False)
    try:
        case_id, core_id = _seed_case_with_issues(tk)

        # 1. Conflict detection catches 90% vs 40%
        conflicts = tk.detect_conflicts(case_id)
        assert len(conflicts) == 1
        assert "numeric_value_divergence" in conflicts[0]["reasons"]

        # 2. Lint catches isolated component, duplicate base name, volatile suffix, and conflict
        lint = tk.lint_graph(case_id)
        assert lint["healthy"] is False
        assert lint["component_count"] == 2
        assert len(lint["isolated_components"]) == 1
        assert len(lint["duplicate_name_candidates"]) == 1
        assert len(lint["volatile_canonical_names"]) == 1

        # 3. Fork preserves exact IDs with zero remapping
        forked = tk.fork_case(case_id, round_note="merge duplicates")
        child_id = forked["case_id"]
        assert forked["cloned_counts"]["entities"] == 5
        assert forked["cloned_counts"]["claims"] == 4

        # 4. Merge duplicates in child case -> heals isolated component!
        mres = tk.merge_entities(child_id, "ENT-HOLDER-A", ["ENT-HOLDER-A-DUP"], canonical_name="Holder A", short_name="Holder A")
        assert mres["claims_updated"] == 1
        lint_after = tk.lint_graph(child_id)
        assert lint_after["component_count"] == 1
        assert lint_after["duplicate_name_candidates"] == []

        # 5. Diff parent vs child case
        diff = tk.diff_cases(case_id, child_id)
        assert diff["removed_entities_count"] == 1
        assert diff["new_sources_count"] == 0

        # 6. Export executive_brief & 8-chapter XSS-safe dossier_html
        tk.call_tool(
            "analyze_graph",
            {"case_id": child_id, "seed_entity_ids": [core_id], "algorithms": ["betweenness", "pagerank"], "edge_statuses": ["verified", "supported", "historical"], "direction": "undirected"},
        )
        brief = tk.export_preset_report(child_id, preset="executive_brief")
        assert brief["preset"] == "executive_brief" and "执行摘要" in brief["markdown"]

        dossier = tk.export_preset_report(child_id, preset="dossier_html")
        html_txt = dossier["html"]
        h2s = re.findall(r"<h2[^>]*id=\"s\d+\"", html_txt)
        assert len(h2s) == 8
        assert "<svg" in html_txt
        assert "<script>alert(1)</script>" not in html_txt
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_txt
    finally:
        tk.close()

    # 7. CLI smoke check for new subcommands
    out_html = tmp_path / "out.html"
    assert cli_main(["export-preset", "--db", str(db), "--case", child_id, "--preset", "dossier_html", "--out", str(out_html)]) == 0
    assert out_html.exists() and out_html.stat().st_size > 1000
    # lint-graph returns 2 when issues remain (numeric conflict)
    assert cli_main(["lint-graph", "--db", str(db), "--case", child_id]) == 2


def test_verify_claim_preserves_structured_fields_and_flags_estimates() -> None:
    tk = NetworkIntelToolkit(db_path=":memory:", allow_live_fetch=False)
    try:
        case_id, core_id = _seed_case_with_issues(tk)
        tk.ledger.upsert_claim(
            case_id,
            {
                "claim_id": "CLM-EST",
                "subject_entity_id": "ENT-FUND-X",
                "predicate": "INVESTED_IN",
                "object_entity_id": core_id,
                "claim_status": "supported",
                "evidence_ids": ["EVI-1", "EVI-2"],
                "numeric_value": 15.0,
                "unit": "%",
                "source_claim_type": "estimate",
                "direction_note": "forward",
            },
        )
        vr = tk.call_tool("verify_claim", {"case_id": case_id, "claim_id": "CLM-EST", "min_independent_source_families": 2})
        assert any("claim_is_estimate" in w for w in vr["warnings"])
        upd = vr["data"]["recommended_claim_update"]
        assert upd["numeric_value"] == 15.0
        assert upd["unit"] == "%"
        assert upd["direction_note"] == "forward"
        assert upd["source_claim_type"] == "estimate"
    finally:
        tk.close()


def test_legacy_v01_sqlite_migration(tmp_path: Path) -> None:
    legacy_db = tmp_path / "legacy_v01.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE cases (case_id TEXT PRIMARY KEY, core_entity_id TEXT NOT NULL, core_name TEXT NOT NULL, core_type TEXT NOT NULL, jurisdiction TEXT, research_objective TEXT NOT NULL, time_range_json TEXT, allowed_source_classes_json TEXT NOT NULL, max_rounds INTEGER NOT NULL DEFAULT 5, current_round INTEGER NOT NULL DEFAULT 0, tool_call_budget INTEGER NOT NULL DEFAULT 100, tool_calls_used INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE entities (case_id TEXT NOT NULL, entity_id TEXT NOT NULL, entity_type TEXT NOT NULL, canonical_name TEXT NOT NULL, aliases_json TEXT NOT NULL DEFAULT '[]', identifiers_json TEXT NOT NULL DEFAULT '[]', jurisdiction TEXT, domain TEXT, resolution_status TEXT NOT NULL DEFAULT 'unresolved', resolution_evidence_ids_json TEXT NOT NULL DEFAULT '[]', is_core INTEGER NOT NULL DEFAULT 0, metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (case_id, entity_id));
        CREATE TABLE claims (case_id TEXT NOT NULL, claim_id TEXT NOT NULL, subject_entity_id TEXT NOT NULL, predicate TEXT NOT NULL, object_entity_id TEXT, event_id TEXT, role TEXT, claim_status TEXT NOT NULL, evidence_ids_json TEXT NOT NULL, valid_from TEXT, valid_to TEXT, event_date TEXT, published_at TEXT, independent_source_families_json TEXT NOT NULL DEFAULT '[]', counter_evidence_ids_json TEXT NOT NULL DEFAULT '[]', limitations_json TEXT NOT NULL DEFAULT '[]', confidence_label TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (case_id, claim_id));
        CREATE TABLE analysis_runs (case_id TEXT NOT NULL, analysis_run_id TEXT NOT NULL, algorithms_json TEXT NOT NULL, projection_json TEXT NOT NULL, results_json TEXT NOT NULL, reliability TEXT NOT NULL, limitations_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, PRIMARY KEY (case_id, analysis_run_id));
        """
    )
    conn.execute("INSERT INTO cases VALUES ('C1','E0','Legacy','company',NULL,'Obj',NULL,'[\"web\"]',5,0,100,0,'2026-01-01Z','2026-01-01Z')")
    conn.execute("INSERT INTO entities VALUES ('C1','E0','company','Legacy','[]','[]',NULL,NULL,'confirmed','[]',1,'{}','2026-01-01Z','2026-01-01Z')")
    conn.commit()
    conn.close()

    ledger = SQLiteLedger(legacy_db)
    try:
        ents = ledger.list_entities("C1")
        assert len(ents) == 1
        assert ents[0]["short_name"] is None
        assert ents[0]["role_tags"] == []
        ledger.upsert_entity("C1", {"entity_id": "E0", "entity_type": "company", "canonical_name": "Legacy", "short_name": "LGC", "display_note": "migrated", "role_tags": ["core"], "resolution_status": "confirmed", "is_core": True})
        assert ledger.get_entity("C1", "E0")["short_name"] == "LGC"
    finally:
        ledger.close()
