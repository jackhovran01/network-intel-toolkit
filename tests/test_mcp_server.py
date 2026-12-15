"""Tests for the MCP JSON-RPC 2.0 stdio server."""

from __future__ import annotations

import io
import json

from network_intel_toolkit import NetworkIntelToolkit
from network_intel_toolkit.mcp_server import MCPStdioServer


def test_mcp_stdio_lifecycle_and_tool_call() -> None:
    tk = NetworkIntelToolkit(db_path=":memory:", allow_live_fetch=False)
    try:
        server = MCPStdioServer(tk)
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "prompts/get", "params": {"name": "orchestrator"}},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "spec://schemas/claim"}},
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "create_research_case",
                    "arguments": {
                        "core_name": "MCP Test Corp",
                        "core_type": "company",
                        "research_objective": "Verify MCP structuredContent response",
                    },
                },
            },
        ]
        stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout = io.StringIO()
        server.serve(stdin=stdin, stdout=stdout)

        responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        assert len(responses) == 7  # notification produces no response

        init_res = responses[0]["result"]
        assert init_res["serverInfo"]["name"] == "network-intel-toolkit"
        assert init_res["protocolVersion"] == "2025-11-25"

        tools = responses[1]["result"]["tools"]
        assert len(tools) == 13

        prompts = [p["name"] for p in responses[2]["result"]["prompts"]]
        assert {"orchestrator", "search_agent", "verification_agent"} == set(prompts)

        assert "Orchestrator" in responses[3]["result"]["messages"][0]["content"]["text"]

        resources = [r["uri"] for r in responses[4]["result"]["resources"]]
        assert "spec://manifest" in resources

        claim_schema_txt = responses[5]["result"]["contents"][0]["text"]
        assert "Evidence-backed Claim" in claim_schema_txt

        call_res = responses[6]["result"]
        assert call_res["isError"] is False
        assert call_res["structuredContent"]["status"] == "complete"
        assert call_res["structuredContent"]["case_id"].startswith("CASE-")
        assert call_res["content"][0]["type"] == "text"
    finally:
        tk.close()
