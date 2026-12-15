"""Tests for manifest loading, Draft 2020-12 validation, and output envelopes."""

from __future__ import annotations

import json
from pathlib import Path

from network_intel_toolkit import NetworkIntelToolkit
from network_intel_toolkit.schemas import (
    get_spec_dir,
    list_tools,
    validate_claim_record,
    validate_tool_output,
)


def test_manifest_exposes_all_13_tools() -> None:
    tools = list_tools()
    names = [t["name"] for t in tools]
    expected = [
        "create_research_case",
        "search_frontier",
        "fetch_source",
        "extract_evidence",
        "resolve_entities",
        "commit_graph_updates",
        "expand_graph",
        "analyze_graph",
        "detect_information_gaps",
        "plan_next_round",
        "verify_claim",
        "get_case_state",
        "export_intelligence_report",
    ]
    assert names == expected


def test_input_and_output_schema_enforcement() -> None:
    tk = NetworkIntelToolkit(db_path=":memory:", allow_live_fetch=False)
    try:
        # Missing required fields -> error envelope still conforms to outputSchema
        bad = tk.call_tool("create_research_case", {"core_name": "OnlyName"})
        assert bad["status"] == "error"
        assert validate_tool_output("create_research_case", bad) == []

        # Valid call -> complete envelope conforms to outputSchema
        ok = tk.call_tool(
            "create_research_case",
            {
                "core_name": "Acme Corp",
                "core_type": "company",
                "research_objective": "Map supply chain",
            },
        )
        assert ok["status"] == "complete"
        assert validate_tool_output("create_research_case", ok) == []
        assert ok["audit"]["tool_name"] == "create_research_case"
        assert len(ok["audit"]["input_hash"]) == 64

        # Unknown case_id -> clean error
        missing = tk.call_tool("get_case_state", {"case_id": "CASE-DOES-NOT-EXIST"})
        assert missing["status"] == "error"
        assert validate_tool_output("get_case_state", missing) == []
    finally:
        tk.close()


def test_claim_schema_requires_evidence() -> None:
    invalid = {
        "claim_id": "CLM-1",
        "subject_entity_id": "ENT-A",
        "predicate": "SUPPLIES",
        "claim_status": "verified",
        "evidence_ids": [],
    }
    errors = validate_claim_record(invalid)
    assert errors

    valid = {**invalid, "evidence_ids": ["EVI-1"]}
    assert validate_claim_record(valid) == []


def test_spec_example_round_task_exists() -> None:
    ex_path = get_spec_dir() / "examples" / "round_task.json"
    data = json.loads(Path(ex_path).read_text(encoding="utf-8"))
    assert data["case_id"] == "CASE-EXAMPLE-001"
    assert "trigger" in data and "budget" in data
