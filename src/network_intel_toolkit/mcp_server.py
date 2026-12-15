"""Standards-compliant MCP JSON-RPC 2.0 stdio server exposing all 13 tools, prompts, and spec resources."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, TextIO

from .models import TOOL_VERSION, TOOLKIT_NAME
from .schemas import get_spec_dir, list_tools, load_manifest, load_prompts
from .service import NetworkIntelToolkit

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _summarize_envelope(tool_name: str, env: dict[str, Any]) -> str:
    status = env.get("status", "unknown")
    case_id = env.get("case_id", "-")
    warns = env.get("warnings") or []
    warn_txt = f" | warnings={len(warns)}" if warns else ""
    data = env.get("data") or {}
    if status == "error":
        return f"[{tool_name}] status=error case={case_id} error={data.get('error', data)}{warn_txt}"
    return f"[{tool_name}] status={status} case={case_id} result_id={env.get('result_id')}{warn_txt}\n{json.dumps(data, ensure_ascii=False, indent=2)[:4000]}"


class MCPStdioServer:
    """Minimal, zero-extra-dependency MCP JSON-RPC 2.0 server over stdio."""

    def __init__(self, toolkit: NetworkIntelToolkit) -> None:
        self.toolkit = toolkit
        self._prompts = load_prompts()
        self._spec_dir = get_spec_dir()

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no id and produce no response.
        if msg_id is None:
            return None

        try:
            if method == "initialize":
                req_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
                chosen = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
                return self._ok(
                    msg_id,
                    {
                        "protocolVersion": chosen,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "prompts": {"listChanged": False},
                            "resources": {"listChanged": False},
                        },
                        "serverInfo": {
                            "name": TOOLKIT_NAME,
                            "version": TOOL_VERSION,
                        },
                        "instructions": (
                            "Graph-algorithm-driven public-source intelligence toolkit. "
                            "Always pass explicit case_id on calls after create_research_case. "
                            "Never treat candidate links or link-prediction scores as facts."
                        ),
                    },
                )

            if method == "ping":
                return self._ok(msg_id, {})

            if method == "tools/list":
                tools_out = [
                    {
                        "name": t["name"],
                        "description": t["description"],
                        "inputSchema": t["inputSchema"],
                        "outputSchema": t["outputSchema"],
                        "annotations": t.get("annotations", {}),
                    }
                    for t in list_tools()
                ]
                return self._ok(msg_id, {"tools": tools_out})

            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                arguments = params.get("arguments") or {}
                envelope = self.toolkit.call_tool(tool_name, arguments)
                return self._ok(
                    msg_id,
                    {
                        "content": [{"type": "text", "text": _summarize_envelope(tool_name, envelope)}],
                        "structuredContent": envelope,
                        "isError": envelope["status"] == "error",
                    },
                )

            if method == "prompts/list":
                prompts = [
                    {"name": name, "description": f"System prompt for {name} role in Network Intelligence Toolkit"}
                    for name in sorted(self._prompts.keys())
                ]
                return self._ok(msg_id, {"prompts": prompts})

            if method == "prompts/get":
                name = str(params.get("name") or "")
                if name not in self._prompts:
                    return self._err(msg_id, -32602, f"Unknown prompt: {name}")
                return self._ok(
                    msg_id,
                    {
                        "description": f"{name} system prompt",
                        "messages": [
                            {
                                "role": "user",
                                "content": {"type": "text", "text": self._prompts[name]},
                            }
                        ],
                    },
                )

            if method == "resources/list":
                return self._ok(
                    msg_id,
                    {
                        "resources": [
                            {
                                "uri": "spec://manifest",
                                "name": "MCP Tools Manifest",
                                "mimeType": "application/json",
                            },
                            {
                                "uri": "spec://schemas/claim",
                                "name": "Evidence-backed Claim JSON Schema",
                                "mimeType": "application/json",
                            },
                            {
                                "uri": "spec://examples/round_task",
                                "name": "Example Round Frontier Task",
                                "mimeType": "application/json",
                            },
                        ]
                    },
                )

            if method == "resources/read":
                uri = str(params.get("uri") or "")
                mapping = {
                    "spec://manifest": self._spec_dir / "tools" / "manifest.json",
                    "spec://schemas/claim": self._spec_dir / "schemas" / "claim.schema.json",
                    "spec://examples/round_task": self._spec_dir / "examples" / "round_task.json",
                }
                path = mapping.get(uri)
                if path is None or not path.exists():
                    return self._err(msg_id, -32002, f"Resource not found: {uri}")
                return self._ok(
                    msg_id,
                    {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": path.read_text(encoding="utf-8"),
                            }
                        ]
                    },
                )

            return self._err(msg_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            return self._err(msg_id, -32603, f"Internal error: {exc}")

    @staticmethod
    def _ok(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _err(msg_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = self._err(None, -32700, f"Parse error: {exc}")
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Network Intelligence Toolkit MCP stdio server")
    parser.add_argument("--db", default=os.environ.get("NETINTEL_DB_PATH", "netintel.db"), help="SQLite database path")
    parser.add_argument("--corpus", default=os.environ.get("NETINTEL_CORPUS_PATH"), help="Optional local authorized JSON corpus path")
    args = parser.parse_args(argv)

    if args.corpus:
        toolkit = NetworkIntelToolkit.from_corpus_file(args.corpus, db_path=args.db, include_http_adapter=True)
    else:
        toolkit = NetworkIntelToolkit(db_path=args.db)

    # Confirm manifest loads cleanly before serving
    _ = load_manifest()
    try:
        MCPStdioServer(toolkit).serve()
    finally:
        toolkit.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
