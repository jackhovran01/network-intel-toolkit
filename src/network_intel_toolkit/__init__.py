"""Network Intelligence Toolkit.

Graph-algorithm-driven iterative public-source intelligence discovery toolkit
implementing the 13 MCP-compatible tools defined in ``spec/tools/manifest.json``.
"""

from .graph_engine import top_nodes
from .models import PREDICATE_GROUPS, SOURCE_CLAIM_TYPES, STANDARD_PREDICATES, TOOL_VERSION
from .ops import detect_conflicts, diff_cases, fork_case, lint_graph, merge_entities
from .security import find_evidence_snippet
from .service import NetworkIntelToolkit

__all__ = [
    "NetworkIntelToolkit",
    "PREDICATE_GROUPS",
    "SOURCE_CLAIM_TYPES",
    "STANDARD_PREDICATES",
    "TOOL_VERSION",
    "detect_conflicts",
    "diff_cases",
    "find_evidence_snippet",
    "fork_case",
    "lint_graph",
    "merge_entities",
    "top_nodes",
]
__version__ = TOOL_VERSION
