"""Industry-news collection pipeline (采集 → 判定 → 入库 → 检索).

Implements the portable methodology in ``docs/methodology-news-pipeline.md``:
batch/window model, multi-source discovery (RSS/sitemap/list/query feeds),
L1/L2 rule funnel with exemptions and site priors, the 14-column contract,
five ingest gates with incremental reconciliation, and retrieval (search /
digest / selfcheck).
"""

from .window import BatchWindow, compute_window, parse_day
from .config import ConfigError, NewsConfig, load_config
from .filter import filter_rows
from .contract import CONTRACT_COLUMNS, to_contract_row, validate_contract_row
from .store import GateError, NewsStore
from .pipeline import PipelineReport, run_pipeline

__all__ = [
    "BatchWindow",
    "compute_window",
    "parse_day",
    "ConfigError",
    "NewsConfig",
    "load_config",
    "filter_rows",
    "CONTRACT_COLUMNS",
    "to_contract_row",
    "validate_contract_row",
    "GateError",
    "NewsStore",
    "PipelineReport",
    "run_pipeline",
]
