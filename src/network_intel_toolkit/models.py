"""Core constants, enums, and deterministic envelope/hashing helpers."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

TOOL_VERSION = "0.2.0"
TOOLKIT_NAME = "network-intel-toolkit"

ENTITY_TYPES = frozenset(
    {
        "company",
        "person",
        "project",
        "patent",
        "product",
        "institution",
        "location",
        "domain",
        "event",
        "other",
    }
)

RESOLUTION_STATUSES = frozenset({"confirmed", "probable", "unresolved", "rejected"})

CLAIM_STATUSES = frozenset(
    {"verified", "supported", "candidate", "contradicted", "unresolved", "historical"}
)

# Candidate / contradicted / unresolved claims never enter factual graph projections.
GRAPH_PROJECTABLE_STATUSES = frozenset({"verified", "supported", "historical"})

SOURCE_CLASSES = frozenset(
    {
        "web",
        "official_registry",
        "patent",
        "procurement",
        "filing",
        "court_public",
        "jobs",
        "academic",
        "news",
        "archive",
    }
)

RELIABILITY_CLASSES = frozenset(
    {
        "official_primary",
        "company_primary",
        "independent_media",
        "specialist",
        "user_generated",
        "unknown",
    }
)

RELIABILITY_WEIGHTS: dict[str, float] = {
    "official_primary": 1.0,
    "company_primary": 0.8,
    "independent_media": 0.75,
    "specialist": 0.75,
    "user_generated": 0.25,
    "unknown": 0.3,
}

# Mapping from source_class to default reliability_class when source doesn't declare one.
SOURCE_CLASS_RELIABILITY: dict[str, str] = {
    "official_registry": "official_primary",
    "patent": "official_primary",
    "procurement": "official_primary",
    "filing": "official_primary",
    "court_public": "official_primary",
    "academic": "specialist",
    "news": "independent_media",
    "jobs": "company_primary",
    "archive": "unknown",
    "web": "unknown",
}

ACCESS_STATUSES = frozenset({"public", "authorized", "unavailable", "blocked"})

SUPPORT_TYPES = frozenset({"supports", "contradicts", "context_only"})

GAP_TYPES = frozenset(
    {"missing_entity", "missing_edge", "missing_role", "missing_time", "missing_evidence"}
)

STANDARD_PREDICATES = frozenset(
    {
        # Ownership & Corporate Control
        "OWNS",
        "SUBSIDIARY_OF",
        "ACQUIRED",
        "INVESTED_IN",
        # Governance & Employment
        "DIRECTOR_OF",
        "EMPLOYED_BY",
        "FORMER_EMPLOYED_BY",
        # Family / Personal Ties (never collapse into COLLABORATES_WITH)
        "SPOUSE_OF",
        "FAMILY_OF",
        # Fund / LP-GP / Co-investment Topology
        "MANAGES_FUND",
        "GP_OF",
        "LP_OF",
        "CO_INVESTED_WITH",
        # Commercial & Supply Chain
        "SUPPLIES",
        "PURCHASES_FROM",
        "COLLABORATES_WITH",
        "LICENSES",
        "LOANED_TO",
        "COMPETES_WITH",
        "BENCHMARK_FOR",
        # Intermediaries & Advisors
        "AUDITED_BY",
        "ADVISED_BY",
        # IP, Events, Legal & Infrastructure
        "FILED_PATENT",
        "INVENTOR_OF",
        "PARTICIPATES_IN",
        "LITIGATES_WITH",
        "LOCATED_IN",
        "OPERATES_DOMAIN",
        "SHARES_CONTACT_WITH",
        "REGULATED_BY",
    }
)

PREDICATE_GROUPS: dict[str, frozenset[str]] = {
    "ownership": frozenset({"OWNS", "SUBSIDIARY_OF", "ACQUIRED", "INVESTED_IN"}),
    "governance": frozenset({"DIRECTOR_OF", "EMPLOYED_BY", "FORMER_EMPLOYED_BY"}),
    "family": frozenset({"SPOUSE_OF", "FAMILY_OF"}),
    "fund": frozenset({"MANAGES_FUND", "GP_OF", "LP_OF", "CO_INVESTED_WITH"}),
    "commercial": frozenset({"SUPPLIES", "PURCHASES_FROM", "COLLABORATES_WITH", "LICENSES", "LOANED_TO"}),
    "competition": frozenset({"COMPETES_WITH", "BENCHMARK_FOR"}),
    "intermediary": frozenset({"AUDITED_BY", "ADVISED_BY"}),
    "ip_legal": frozenset({"FILED_PATENT", "INVENTOR_OF", "PARTICIPATES_IN", "LITIGATES_WITH", "REGULATED_BY"}),
    "signal": frozenset({"LOCATED_IN", "OPERATES_DOMAIN", "SHARES_CONTACT_WITH"}),
}

SOURCE_CLAIM_TYPES = frozenset(
    {"audited", "filing", "registry", "company_claim", "media_secondary", "estimate", "unknown"}
)

SOURCE_CLAIM_TYPE_WEIGHTS: dict[str, float] = {
    "audited": 1.0,
    "filing": 0.95,
    "registry": 0.95,
    "company_claim": 0.65,
    "media_secondary": 0.60,
    "estimate": 0.40,
    "unknown": 0.50,
}

# Default role templates for Event nodes used by gap detection.
DEFAULT_EVENT_ROLE_TEMPLATES: dict[str, list[str]] = {
    "procurement": ["buyer", "supplier", "contractor", "approver"],
    "project": ["owner", "contractor", "partner", "supplier", "regulator"],
    "m_and_a": ["acquirer", "target", "advisor"],
    "patent": ["applicant", "inventor", "assignee"],
    "licensing": ["licensor", "licensee"],
    "lawsuit": ["plaintiff", "defendant", "court"],
    "partnership": ["partner"],
    "regulatory": ["regulator", "subject"],
    "generic": ["owner", "participant", "counterparty"],
}

# Initial frontier priority formula weights from README Section 6.
DEFAULT_PRIORITY_WEIGHTS: dict[str, float] = {
    "core_relevance": 0.20,
    "bridge_value": 0.20,
    "novelty": 0.15,
    "gap_severity": 0.15,
    "temporal_signal": 0.10,
    "source_coverage_gap": 0.10,
    "verifiability": 0.10,
}

# Tools that mutate case/graph ledger state (consistent with manifest annotations).
MUTATING_TOOLS = frozenset({"create_research_case", "commit_graph_updates"})

# Tools that count against external/research tool call budgets (all except pure inspection).
UNBUDGETED_TOOLS = frozenset({"get_case_state", "export_intelligence_report"})


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonical_json(obj: Any) -> str:
    """Serialize any JSON-compatible value canonically for hashing."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    """Return hex SHA-256 digest of a UTF-8 string."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def new_id(prefix: str, seed: str | None = None) -> str:
    """Generate a prefixed ID, optionally deterministic when ``seed`` is provided."""
    if seed is not None:
        digest = sha256_text(f"{prefix}:{seed}")[:12].upper()
        return f"{prefix}-{digest}"
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


def normalize_name(name: str) -> str:
    """Normalize an entity name for matching while keeping CJK characters intact."""
    import re

    lowered = name.strip().lower()
    # Collapse whitespace and remove common punctuation separators.
    lowered = re.sub(r"[\s\-_.,，。、·()（）\[\]【】\"'“”‘’]+", "", lowered)
    return lowered


def normalize_identifier(value: str) -> str:
    """Normalize an identifier value (uppercase, strip whitespace/hyphens)."""
    import re

    return re.sub(r"[\s\-_/]+", "", value.strip().upper())


def parse_iso_date(value: str | None) -> str | None:
    """Validate/normalize a date string to ``YYYY-MM-DD`` when possible."""
    if not value:
        return None
    s = value.strip()
    if len(s) >= 10:
        candidate = s[:10]
        try:
            datetime.strptime(candidate, "%Y-%m-%d")
            return candidate
        except ValueError:
            pass
    for fmt in ("%Y/%m/%d", "%Y.%m.%d", "%Y-%m", "%Y"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def date_in_range(
    date_value: str | None,
    date_from: str | None = None,
    date_to: str | None = None,
    *,
    include_undated: bool = True,
) -> bool:
    """Check whether an ISO date falls within an inclusive [date_from, date_to] range."""
    if not date_from and not date_to:
        return True
    parsed = parse_iso_date(date_value)
    if not parsed:
        return include_undated
    if date_from and parsed < date_from:
        return False
    if date_to and parsed > date_to:
        return False
    return True


def build_envelope(
    *,
    tool_name: str,
    input_payload: dict[str, Any],
    status: str,
    data: dict[str, Any],
    case_id: str | None = None,
    warnings: list[str] | None = None,
    result_id: str | None = None,
    activity_id: str | None = None,
) -> dict[str, Any]:
    """Construct an MCP structuredContent envelope matching manifest outputSchema."""
    if status not in {"complete", "partial", "error"}:
        raise ValueError(f"Invalid envelope status: {status}")
    env: dict[str, Any] = {
        "status": status,
        "result_id": result_id or new_id("RES"),
        "data": data,
        "warnings": list(warnings or []),
        "audit": {
            "activity_id": activity_id or new_id("ACT"),
            "tool_name": tool_name,
            "executed_at": utc_now_iso(),
            "input_hash": sha256_text(canonical_json(input_payload)),
        },
    }
    if case_id is not None:
        env["case_id"] = case_id
    return env
