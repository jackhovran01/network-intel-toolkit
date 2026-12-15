"""Schema loader and Draft 2020-12 validator grounded in ``spec/``."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker


def get_spec_dir() -> Path:
    """Locate the specification directory containing manifest, schemas, and prompts."""
    env_dir = os.environ.get("NETINTEL_SPEC_DIR")
    if env_dir:
        candidate = Path(env_dir).expanduser().resolve()
        if candidate.is_dir():
            return candidate
    # Repo layout: <root>/src/network_intel_toolkit/schemas.py -> <root>/spec
    repo_spec = Path(__file__).resolve().parents[2] / "spec"
    if repo_spec.is_dir():
        return repo_spec
    cwd_spec = Path.cwd() / "spec"
    if cwd_spec.is_dir():
        return cwd_spec
    raise FileNotFoundError(
        "Could not locate spec directory. Set NETINTEL_SPEC_DIR or run from the repository root."
    )


@lru_cache(maxsize=1)
def load_manifest() -> dict[str, Any]:
    """Load and cache ``spec/tools/manifest.json``."""
    path = get_spec_dir() / "tools" / "manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def load_claim_schema() -> dict[str, Any]:
    """Load and cache ``spec/schemas/claim.schema.json``."""
    path = get_spec_dir() / "schemas" / "claim.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _tool_map() -> dict[str, dict[str, Any]]:
    manifest = load_manifest()
    return {tool["name"]: tool for tool in manifest["tools"]}


@lru_cache(maxsize=32)
def _input_validator(tool_name: str) -> Draft202012Validator:
    tool = get_tool_definition(tool_name)
    return Draft202012Validator(tool["inputSchema"], format_checker=FormatChecker())


@lru_cache(maxsize=32)
def _output_validator(tool_name: str) -> Draft202012Validator:
    tool = get_tool_definition(tool_name)
    return Draft202012Validator(tool["outputSchema"], format_checker=FormatChecker())


@lru_cache(maxsize=1)
def _claim_validator() -> Draft202012Validator:
    return Draft202012Validator(load_claim_schema(), format_checker=FormatChecker())


def list_tools() -> list[dict[str, Any]]:
    """Return all tool definitions from the manifest."""
    return list(load_manifest()["tools"])


def get_tool_definition(tool_name: str) -> dict[str, Any]:
    """Return the manifest definition for a single tool."""
    tools = _tool_map()
    if tool_name not in tools:
        raise KeyError(f"Unknown tool: {tool_name}")
    return tools[tool_name]


def validate_tool_input(tool_name: str, payload: dict[str, Any]) -> list[str]:
    """Validate input arguments against the tool's JSON Schema; return error strings."""
    validator = _input_validator(tool_name)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors]


def validate_tool_output(tool_name: str, envelope: dict[str, Any]) -> list[str]:
    """Validate a tool output envelope against the tool's outputSchema."""
    validator = _output_validator(tool_name)
    errors = sorted(validator.iter_errors(envelope), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors]


def validate_claim_record(claim: dict[str, Any]) -> list[str]:
    """Validate a claim object against ``spec/schemas/claim.schema.json``."""
    validator = _claim_validator()
    errors = sorted(validator.iter_errors(claim), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors]


def load_prompts() -> dict[str, str]:
    """Load all system prompts shipped in ``spec/prompts/``."""
    prompts_dir = get_spec_dir() / "prompts"
    if not prompts_dir.is_dir():
        return {}
    result: dict[str, str] = {}
    for md in sorted(prompts_dir.glob("*.md")):
        result[md.stem] = md.read_text(encoding="utf-8")
    return result
