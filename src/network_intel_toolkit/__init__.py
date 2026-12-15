"""Network Intelligence Toolkit.

Graph-algorithm-driven iterative public-source intelligence discovery toolkit
implementing the 13 MCP-compatible tools defined in ``spec/tools/manifest.json``.
"""

from .service import NetworkIntelToolkit
from .models import TOOL_VERSION

__all__ = ["NetworkIntelToolkit", "TOOL_VERSION"]
__version__ = TOOL_VERSION
