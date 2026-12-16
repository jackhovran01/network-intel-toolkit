"""Command-line interface for Network Intelligence Toolkit."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .mcp_server import main as mcp_main
from .schemas import list_tools
from .service import NetworkIntelToolkit


def _build_toolkit(db: str, corpus: str | None) -> NetworkIntelToolkit:
    if corpus:
        return NetworkIntelToolkit.from_corpus_file(corpus, db_path=db, include_http_adapter=False)
    return NetworkIntelToolkit(db_path=db)


def run_demo_workflow(corpus_path: Path, db_path: str = ":memory:", output_dir: Path | None = None) -> dict[str, Any]:
    """Run a realistic Round 0 -> Round 1 -> Analyze -> Gaps -> Plan -> Round 2 -> Verify -> Export demo."""
    tk = NetworkIntelToolkit.from_corpus_file(corpus_path, db_path=db_path, include_http_adapter=False)
    try:
        # Round 0: Create case with fixed core node
        c_res = tk.call_tool(
            "create_research_case",
            {
                "core_name": "星澜新能源科技有限公司",
                "core_type": "company",
                "jurisdiction": "CN",
                "known_identifiers": [
                    {"type": "USCC", "value": "91310000MA1FL0018X", "jurisdiction": "CN"},
                    {"type": "DOMAIN", "value": "xinglan-energy.example", "jurisdiction": "GLOBAL"},
                ],
                "known_aliases": ["星澜新能源", "Xinglan New Energy"],
                "research_objective": "梳理核心企业的供应链、共同项目、专利、并购传闻核验与关键桥接节点。",
                "time_range": {"from": "2023-01-01", "to": "2026-12-15"},
                "allowed_source_classes": [
                    "official_registry", "procurement", "patent", "filing", "news", "web"
                ],
                "max_rounds": 5,
                "tool_call_budget": 100,
            },
        )
        case_id = c_res["case_id"]
        core_id = c_res["data"]["core_entity_id"]

        # Seed initial plan (Round 1)
        plan1 = tk.call_tool("plan_next_round", {"case_id": case_id, "core_entity_id": core_id})
        seed_task = plan1["data"]["planned_tasks"][0]

        # Round 1: Search frontier
        srch = tk.call_tool(
            "search_frontier",
            {
                "case_id": case_id,
                "round_id": seed_task["round_id"],
                "frontier_task_id": seed_task["frontier_task_id"],
                "target_entity_ids": seed_task["target_entity_ids"],
                "query_intents": ["采购", "项目", "收购", "专利", "合作", "供应链"],
                "source_classes": seed_task["source_classes"],
                "max_queries": 10,
                "max_results_per_query": 20,
            },
        )

        # Fetch every candidate source (one intentionally returns 403 blocked, one has prompt injection!)
        fetched_ids: list[str] = []
        blocked_urls: list[str] = []
        for hit in srch["data"]["candidate_sources"]:
            f_res = tk.call_tool("fetch_source", {"case_id": case_id, "url": hit["url"], "fetch_mode": "text"})
            if f_res["data"].get("access_status") in {"public", "authorized"}:
                fetched_ids.append(f_res["data"]["source_id"])
            else:
                blocked_urls.append(hit["url"])

        # Extract evidence from all accessible sources
        all_ev_ids: list[str] = []
        all_entities_map: dict[str, dict[str, Any]] = {}
        all_events_map: dict[str, dict[str, Any]] = {}
        all_claims_map: dict[str, dict[str, Any]] = {}
        mentions_to_resolve: list[dict[str, Any]] = []

        # Register key entities from official corpus first so extraction can link mentions cleanly.
        for sid in fetched_ids:
            ext = tk.call_tool(
                "extract_evidence",
                {
                    "case_id": case_id,
                    "source_id": sid,
                    "extract_types": ["entities", "events", "relationships", "dates", "identifiers", "tables", "claims"],
                    "focus_entity_ids": [core_id],
                },
            )
            for ev in ext["data"]["evidence_records"]:
                all_ev_ids.append(ev["evidence_id"])
            for m in ext["data"]["entities"]:
                mentions_to_resolve.append(m)
            for evt in ext["data"]["events"]:
                all_events_map[evt["event_id"]] = evt

        # Demonstrate conservative entity resolution (including homonym 张伟!)
        res_out = tk.call_tool(
            "resolve_entities",
            {
                "case_id": case_id,
                "mentions": [
                    {
                        "mention_id": "MNT-DEMO-CORE",
                        "name": "星澜新能源科技有限公司",
                        "entity_type": "company",
                        "identifiers": [{"type": "USCC", "value": "91310000MA1FL0018X", "jurisdiction": "CN"}],
                    },
                    {
                        "mention_id": "MNT-DEMO-ZHANG-1",
                        "name": "张伟",
                        "entity_type": "person",
                        "context": "星澜新能源科技有限公司 电池研发工程师",
                    },
                ],
                "auto_merge_threshold": 0.98,
            },
        )

        # Register entities explicitly (keeping two 张伟 separate as unresolved!)
        ent_huachen = "ENT-HUACHEN"
        ent_mingyuan = "ENT-MINGYUAN"
        ent_yuanhang = "ENT-YUANHANG"
        ent_qiming = "ENT-QIMING"
        ent_hongtu = "ENT-HONGTU"
        ent_zhang_a = "ENT-ZHANGWEI-XL"
        ent_zhang_b = "ENT-ZHANGWEI-HT"

        entities_to_commit = [
            {"entity_id": ent_huachen, "entity_type": "company", "canonical_name": "华辰材料集团", "identifiers": [{"type": "USCC", "value": "91320000MA1HC0029Y", "jurisdiction": "CN"}], "jurisdiction": "CN", "resolution_status": "confirmed"},
            {"entity_id": ent_mingyuan, "entity_type": "company", "canonical_name": "明远自动化股份有限公司", "identifiers": [{"type": "USCC", "value": "91310000MA1MY0037Z", "jurisdiction": "CN"}], "jurisdiction": "CN", "resolution_status": "confirmed"},
            {"entity_id": ent_yuanhang, "entity_type": "company", "canonical_name": "远航精密制造有限公司", "identifiers": [], "jurisdiction": "CN", "resolution_status": "probable"},
            {"entity_id": ent_qiming, "entity_type": "company", "canonical_name": "启明电芯有限公司", "identifiers": [{"type": "USCC", "value": "91440300MA5QM0041K", "jurisdiction": "CN"}], "jurisdiction": "CN", "resolution_status": "confirmed"},
            {"entity_id": ent_hongtu, "entity_type": "company", "canonical_name": "鸿途咨询有限公司", "identifiers": [], "jurisdiction": "CN", "resolution_status": "probable"},
            {"entity_id": ent_zhang_a, "entity_type": "person", "canonical_name": "张伟", "jurisdiction": "CN", "resolution_status": "unresolved"},
            {"entity_id": ent_zhang_b, "entity_type": "person", "canonical_name": "张伟", "jurisdiction": "CN", "resolution_status": "unresolved"},
        ]

        # Re-run extraction now that entities exist so claims link cleanly to entity IDs
        tk.call_tool(
            "commit_graph_updates",
            {
                "case_id": case_id,
                "source_ids": fetched_ids,
                "evidence_ids": all_ev_ids,
                "entity_records": entities_to_commit,
                "event_records": list(all_events_map.values()),
                "idempotency_key": "demo-seed-entities-events-v1",
            },
        )

        # Build source lookup to verify exact evidence linkage
        src_list = tk.ledger.list_sources(case_id)
        src_by_doc = {s["metadata"].get("doc_id"): s["source_id"] for s in src_list}

        def ev_for(doc_id: str, needle: str, support_type: str = "supports") -> str:
            sid = src_by_doc[doc_id]
            src = tk.ledger.get_source(case_id, sid)
            assert src is not None
            for seg in src["segments"]:
                if needle in seg["text"]:
                    eid = f"EVI-DEMO-{doc_id}-{seg['locator'].replace(':', '_')}"
                    tk.ledger.upsert_evidence(
                        case_id,
                        {
                            "evidence_id": eid,
                            "source_id": sid,
                            "quote_or_excerpt": seg["text"][:400],
                            "locator": seg["locator"],
                            "support_type": support_type,
                            "extraction_method": "demo_curated",
                            "extraction_agent": "demo-runner",
                            "content_hash": src["content_hash"],
                        },
                    )
                    return eid
            raise RuntimeError(f"Segment containing {needle!r} not found in {doc_id}")

        ev_proc = ev_for("DOC-01", "华辰材料集团")
        ev_reg = ev_for("DOC-02", "华辰材料集团")
        ev_proj_xl = ev_for("DOC-03", "星澜新能源科技有限公司")
        ev_proj_my = ev_for("DOC-03", "明远自动化股份有限公司")
        ev_synd_a = ev_for("DOC-04", "远航精密制造有限公司")
        ev_synd_b = ev_for("DOC-05", "远航精密制造有限公司")
        ev_rumor = ev_for("DOC-06", "启明电芯有限公司")
        ev_deny = ev_for("DOC-07", "终止", support_type="contradicts")
        ev_yh_proj = ev_for("DOC-08", "远航精密制造有限公司")
        ev_hc_yh = ev_for("DOC-08", "华辰材料集团")

        evt_lingang = "EVT-LINGANG-2025"
        evt_suzhou = "EVT-SUZHOU-2026"
        demo_events = [
            {"event_id": evt_lingang, "event_type": "project", "title": "2025临港固态电池产线项目", "event_date": "2025-06-15", "evidence_ids": [ev_proj_xl, ev_proj_my]},
            {"event_id": evt_suzhou, "event_type": "procurement", "title": "2026苏州智能制造招标项目", "event_date": "2026-03-10", "evidence_ids": [ev_yh_proj, ev_hc_yh]},
        ]

        demo_claims = [
            # Verified: 2 independent official/company source families
            {"claim_id": "CLM-SUP-HC-XL", "subject_entity_id": ent_huachen, "predicate": "SUPPLIES", "object_entity_id": core_id, "claim_status": "verified", "evidence_ids": [ev_proc, ev_reg], "event_date": "2025-04-20", "published_at": "2025-05-01"},
            # Event modeling: co-participants in 临港 project (NOT direct COLLABORATES_WITH!)
            {"claim_id": "CLM-PART-XL-LG", "subject_entity_id": core_id, "predicate": "PARTICIPATES_IN", "event_id": evt_lingang, "role": "owner", "claim_status": "verified", "evidence_ids": [ev_proj_xl], "event_date": "2025-06-15", "published_at": "2025-06-18"},
            {"claim_id": "CLM-PART-MY-LG", "subject_entity_id": ent_mingyuan, "predicate": "PARTICIPATES_IN", "event_id": evt_lingang, "role": "contractor", "claim_status": "verified", "evidence_ids": [ev_proj_my], "event_date": "2025-06-15", "published_at": "2025-06-18"},
            # Syndicated PR pair: DOC-04 & DOC-05 share same press release text -> 1 source family -> stays supported!
            {"claim_id": "CLM-SUP-YH-MY", "subject_entity_id": ent_yuanhang, "predicate": "SUPPLIES", "object_entity_id": ent_mingyuan, "claim_status": "supported", "evidence_ids": [ev_synd_a, ev_synd_b], "event_date": "2025-09-12", "published_at": "2025-09-15"},
            # Bridge link into Suzhou project
            {"claim_id": "CLM-PART-HC-SZ", "subject_entity_id": ent_huachen, "predicate": "PARTICIPATES_IN", "event_id": evt_suzhou, "role": "buyer", "claim_status": "verified", "evidence_ids": [ev_hc_yh], "event_date": "2026-03-10", "published_at": "2026-03-12"},
            {"claim_id": "CLM-PART-YH-SZ", "subject_entity_id": ent_yuanhang, "predicate": "PARTICIPATES_IN", "event_id": evt_suzhou, "role": "supplier", "claim_status": "verified", "evidence_ids": [ev_yh_proj], "event_date": "2026-03-10", "published_at": "2026-03-12"},
            # Contradicted rumor: acquired 启明电芯 -> contradicted by official filing DOC-07!
            {"claim_id": "CLM-ACQ-XL-QM", "subject_entity_id": core_id, "predicate": "ACQUIRED", "object_entity_id": ent_qiming, "claim_status": "candidate", "evidence_ids": [ev_rumor], "event_date": "2026-01-10", "published_at": "2026-01-11"},
        ]

        # Commit entities, events, claims + candidate_links (kept strictly separate)
        tk.call_tool(
            "commit_graph_updates",
            {
                "case_id": case_id,
                "event_records": demo_events,
                "claim_records": demo_claims,
                "candidate_links": [
                    {
                        "candidate_id": "CND-XL-YH",
                        "source_entity_id": core_id,
                        "target_entity_id": ent_yuanhang,
                        "candidate_relation_types": ["SUPPLIES", "COLLABORATES_WITH"],
                        "algorithm_scores": {"note": "pending_analysis"},
                        "triggering_paths": [[core_id, ent_huachen, evt_suzhou, ent_yuanhang]],
                        "search_questions": ["星澜新能源与远航精密是否存在直接供货或合作关系？"],
                        "status": "pending",
                    }
                ],
                "idempotency_key": "demo-commit-claims-v1",
            },
        )

        # Verify syndicated claim (must stay supported, only 1 family!) & contradicted rumor (must become contradicted!)
        ver_synd = tk.call_tool(
            "verify_claim",
            {"case_id": case_id, "claim_id": "CLM-SUP-YH-MY", "min_independent_source_families": 2},
        )
        ver_rumor = tk.call_tool(
            "verify_claim",
            {"case_id": case_id, "claim_id": "CLM-ACQ-XL-QM", "min_independent_source_families": 2},
        )
        # Commit verification updates atomically
        tk.call_tool(
            "commit_graph_updates",
            {
                "case_id": case_id,
                "claim_records": [
                    ver_synd["data"]["recommended_claim_update"],
                    ver_rumor["data"]["recommended_claim_update"],
                ],
                "idempotency_key": "demo-apply-verifications-v1",
            },
        )

        # Round 3: Analyze typed graph with all key algorithms
        analysis = tk.call_tool(
            "analyze_graph",
            {
                "case_id": case_id,
                "seed_entity_ids": [core_id],
                "algorithms": [
                    "typed_bfs", "degree", "pagerank", "betweenness",
                    "louvain", "leiden", "k_core", "articulation_points",
                    "bridges", "burt_constraint", "effective_size",
                    "common_neighbors", "adamic_adar", "resource_allocation",
                    "jaccard", "temporal_delta",
                ],
                "edge_statuses": ["verified"],
                "direction": "directed",
                "time_window": {"from": "2025-01-01", "to": "2026-12-15"},
                "max_hops": 3,
            },
        )

        # Round 4: Detect all 5 gap classes
        gaps = tk.call_tool(
            "detect_information_gaps",
            {
                "case_id": case_id,
                "core_entity_id": core_id,
                "neighborhood_depth": 3,
                "min_gap_severity": 0.3,
            },
        )

        # Round 5: Plan next round driven by graph analysis & gaps
        plan2 = tk.call_tool(
            "plan_next_round",
            {
                "case_id": case_id,
                "core_entity_id": core_id,
                "analysis_run_ids": [analysis["data"]["analysis_run_id"]],
                "gap_ids": [g["gap_id"] for g in gaps["data"]["gaps"][:10]],
                "max_tasks": 10,
                "round_budget": 40,
            },
        )

        # Export Markdown & JSON reports
        state = tk.call_tool("get_case_state", {"case_id": case_id})
        rep_md = tk.call_tool("export_intelligence_report", {"case_id": case_id, "format": "markdown"})
        rep_json = tk.call_tool("export_intelligence_report", {"case_id": case_id, "format": "json"})

        if output_dir is not None:
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "demo_report.md").write_text(rep_md["data"]["markdown"], encoding="utf-8")
            (output_dir / "demo_report.json").write_text(
                json.dumps(rep_json["data"]["report"], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        return {
            "case_id": case_id,
            "core_entity_id": core_id,
            "fetched_sources": len(fetched_ids),
            "blocked_sources": len(blocked_urls),
            "syndicated_claim_status": ver_synd["data"]["recommended_status"],
            "syndicated_independent_families": ver_synd["data"]["independent_source_family_count"],
            "contradicted_claim_status": ver_rumor["data"]["recommended_status"],
            "homonym_resolution_status": res_out["data"]["resolutions"][1]["resolution_status"],
            "graph_summary": state["data"]["graph_summary"],
            "articulation_points": analysis["data"]["results"]["articulation_points"],
            "gap_counts": gaps["data"]["counts_by_type"],
            "next_round_tasks": len(plan2["data"]["planned_tasks"]),
            "report_preview_lines": len(rep_md["data"]["markdown"].splitlines()),
        }
    finally:
        tk.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="netintel", description="Network Intelligence Toolkit CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("tools", help="List all 13 MCP-compatible tools defined in manifest.json")

    p_call = sub.add_parser("call", help="Invoke a single toolkit tool")
    p_call.add_argument("tool_name", help="Tool name from manifest.json")
    p_call.add_argument("--args", default="{}", help="JSON arguments string")
    p_call.add_argument("--db", default="netintel.db", help="SQLite DB path")
    p_call.add_argument("--corpus", default=None, help="Optional authorized local JSON corpus path")

    p_mcp = sub.add_parser("mcp", help="Run the MCP JSON-RPC 2.0 stdio server")
    p_mcp.add_argument("--db", default="netintel.db", help="SQLite DB path")
    p_mcp.add_argument("--corpus", default=None, help="Optional authorized local JSON corpus path")

    p_demo = sub.add_parser("demo", help="Run the offline end-to-end sample intelligence workflow")
    p_demo.add_argument(
        "--corpus",
        default=str(Path(__file__).resolve().parents[2] / "examples" / "sample_corpus.json"),
        help="Path to sample corpus JSON",
    )
    p_demo.add_argument("--output-dir", default="reports", help="Directory to save generated demo reports")

    p_lint = sub.add_parser("lint-graph", help="Check a case ledger for isolated components, duplicate names, collisions, and conflicts")
    p_lint.add_argument("--db", required=True, help="SQLite DB path")
    p_lint.add_argument("--case", required=True, help="Case ID")

    p_fork = sub.add_parser("fork", help="Clone an existing case ledger into a new round without ID remapping")
    p_fork.add_argument("--db", required=True, help="SQLite DB path")
    p_fork.add_argument("--case", required=True, help="Source Case ID")
    p_fork.add_argument("--note", default=None, help="Optional round note")

    p_diff = sub.add_parser("diff", help="Diff two research cases (entities, sources, claims, centrality movers)")
    p_diff.add_argument("--db", required=True, help="SQLite DB path")
    p_diff.add_argument("--old", required=True, help="Old Case ID")
    p_diff.add_argument("--new", required=True, help="New Case ID")

    p_merge = sub.add_parser("merge-entities", help="Transactionally merge duplicate entity nodes into keep_id")
    p_merge.add_argument("--db", required=True, help="SQLite DB path")
    p_merge.add_argument("--case", required=True, help="Case ID")
    p_merge.add_argument("--keep", required=True, help="Entity ID to keep")
    p_merge.add_argument("--drop", nargs="+", required=True, help="One or more duplicate entity IDs to merge and remove")
    p_merge.add_argument("--short-name", default=None, help="Optional clean short display name")

    p_exp = sub.add_parser("export-preset", help="Export executive_brief (Markdown) or dossier_html (8-chapter HTML)")
    p_exp.add_argument("--db", required=True, help="SQLite DB path")
    p_exp.add_argument("--case", required=True, help="Case ID")
    p_exp.add_argument("--preset", choices=["executive_brief", "dossier_html"], default="dossier_html")
    p_exp.add_argument("--out", required=True, help="Output file path")

    from .news.cli import add_news_parser

    add_news_parser(sub)

    args = parser.parse_args(argv)
    if args.command == "tools":
        for tool in list_tools():
            ro = "RO" if tool.get("annotations", {}).get("readOnlyHint") else "RW"
            print(f"  [{ro}] {tool['name']:30s} - {tool['description']}")
        return 0

    if args.command == "mcp":
        mcp_args = ["--db", args.db]
        if args.corpus:
            mcp_args.extend(["--corpus", args.corpus])
        return mcp_main(mcp_args)

    if args.command == "call":
        tk = _build_toolkit(args.db, args.corpus)
        try:
            payload = json.loads(args.args)
            env = tk.call_tool(args.tool_name, payload)
            print(json.dumps(env, ensure_ascii=False, indent=2))
            return 1 if env["status"] == "error" else 0
        finally:
            tk.close()

    if args.command == "demo":
        summary = run_demo_workflow(Path(args.corpus), output_dir=Path(args.output_dir))
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if args.command == "news":
        from .news.cli import run_news

        return run_news(args)

    if args.command in {"lint-graph", "fork", "diff", "merge-entities", "export-preset"}:
        tk = NetworkIntelToolkit(db_path=args.db, allow_live_fetch=False)
        try:
            if args.command == "lint-graph":
                out = tk.lint_graph(args.case)
                print(json.dumps(out, ensure_ascii=False, indent=2))
                return 0 if out["healthy"] else 2
            if args.command == "fork":
                out = tk.fork_case(args.case, round_note=args.note)
                print(json.dumps(out, ensure_ascii=False, indent=2))
                return 0
            if args.command == "diff":
                out = tk.diff_cases(args.old, args.new)
                print(json.dumps(out, ensure_ascii=False, indent=2))
                return 0
            if args.command == "merge-entities":
                out = tk.merge_entities(args.case, args.keep, args.drop, short_name=args.short_name)
                print(json.dumps(out, ensure_ascii=False, indent=2))
                return 0
            if args.command == "export-preset":
                res = tk.export_preset_report(args.case, preset=args.preset)
                content = res["html"] if args.preset == "dossier_html" else res["markdown"]
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(content, encoding="utf-8")
                print(json.dumps({"written": str(out_path), "bytes": len(content.encode("utf-8")), "preset": args.preset}, ensure_ascii=False))
                return 0
        finally:
            tk.close()

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
