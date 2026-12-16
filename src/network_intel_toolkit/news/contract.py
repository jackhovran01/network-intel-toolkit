"""14-column data contract: mapping, validation, and alias normalization (methodology §2.1/§10.3).

The contract is the seam between producers (crawler, primary sources, LLM
sub-agents) and the load layer. Validation distinguishes:

* **fatal** — the row must never enter the DB (G1 drops it): missing required
  fields, bad dates, bad URLs, invented enum values.
* **shell** — content-empty rows (G2 stops the batch when > max_shells).
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

__all__ = [
    "CONTRACT_COLUMNS",
    "OPTIONAL_COLUMNS",
    "ALIAS",
    "to_contract_row",
    "from_contract_row",
    "validate_contract_row",
    "load_contract_csv",
    "write_contract_csv",
]

# 列名与顺序不可改 (§2.1)
CONTRACT_COLUMNS = [
    "标题",
    "核心主体",
    "板块",
    "链接",
    "日期",
    "摘要",
    "全文",
    "信源",
    "信源等级",
    "地区",
    "关键词",
    "评分",
    "是否论文",
    "DOI",
]

OPTIONAL_COLUMNS = [
    "来源类型",
    "origin_url",
    "crawler_track",
    "date_source",
    "date_precision",
    "body_len",
    "out_of_window",
    "warnings",
    "filter_note",
]

# 别名表 (§10.3): 大小写不敏感、中英文混吃、缺列按空处理
ALIAS: dict[str, list[str]] = {
    "title": ["title", "标题", "名称/标题", "新闻标题", "题目"],
    "core_subject": ["core_subject", "核心主体", "主体"],
    "board": ["board", "板块", "分类板块"],
    "url": ["url", "source_url", "链接", "参考url", "reference_url", "原文链接"],
    "origin_url": ["origin_url", "转载页地址", "转载链接", "转载页"],
    "event_date": [
        "event_date",
        "日期",
        "事件日期",
        "事件日",
        "首次检索日期",
        "发生日期",
        "发布时间",
        "发布日期",
    ],
    "summary": ["summary", "summary_report", "摘要", "报告摘要"],
    "full_text": ["full_text", "全文", "正文", "content", "正文全文"],
    "source": ["source", "source_name", "信源", "来源", "站点"],
    "grade": ["grade", "source_grade", "信源等级"],
    "region": ["region", "地区"],
    "keywords": ["keywords", "关键词"],
    "score": ["score", "评分"],
    "is_paper": ["is_paper", "是否论文"],
    "doi": ["doi", "DOI"],
    "crawler_track": ["crawler_track", "track", "通道"],
    "filter_note": ["filter_note", "判定备注"],
    "warnings": ["warnings", "告警"],
    "out_of_window": ["out_of_window", "超窗"],
    "date_source": ["date_source", "日期来源"],
    "date_precision": ["date_precision", "日期精度"],
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BOARD_ENUM: set[str] | None = None  # populated by set_board_enum()
_REGION_ENUM: set[str] | None = None


def set_enums(board_keys: list[str], regions: list[str]) -> None:
    """Register allowed 板块/地区 values for contract validation."""
    global _BOARD_ENUM, _REGION_ENUM
    _BOARD_ENUM = set(board_keys) if board_keys else None
    _REGION_ENUM = set(regions) if regions else None


def _norm_key(key: str) -> str:
    return re.sub(r"[\s_\-]+", "", (key or "").strip()).lower()


_ALIAS_INDEX: dict[str, str] = { _norm_key(alias): field for field, aliases in ALIAS.items() for alias in aliases }


def to_contract_row(row: dict[str, Any]) -> dict[str, str]:
    """Map an internal pipeline row to the 14-column Chinese contract."""
    def g(*names: str, default: str = "") -> str:
        for n in names:
            if n in row and row[n] not in (None, ""):
                return str(row[n])
        return default

    out = {
        "标题": g("title"),
        "核心主体": g("core_subject"),
        "板块": g("board"),
        "链接": g("url", "source_url"),
        "日期": g("event_date"),
        "摘要": g("summary"),
        "全文": g("full_text", "body"),
        "信源": g("source", "source_name"),
        "信源等级": g("grade", "source_grade"),
        "地区": g("region"),
        "关键词": g("keywords"),
        "评分": str(row.get("score", "") or ""),
        "是否论文": "是" if str(row.get("is_paper", "")).lower() in {"1", "true", "是", "yes"} else "否",
        "DOI": g("doi"),
    }
    for opt in OPTIONAL_COLUMNS:
        val = row.get(opt, "")
        if val not in (None, ""):
            out[opt] = str(val)
    return out


def from_contract_row(crow: dict[str, Any]) -> dict[str, Any]:
    """Map a (possibly aliased) CSV row to internal keys — §10.3 alias table."""
    out: dict[str, Any] = {}
    for raw_key, raw_val in crow.items():
        key = _ALIAS_INDEX.get(_norm_key(str(raw_key)))
        if key is None:
            continue
        if key in out:
            continue  # first alias wins (a row carrying both source_url and URL keeps the first)
        out[key] = (raw_val or "").strip() if isinstance(raw_val, str) else raw_val
    # Chinese contract enums back to internal vocabulary
    if out.get("is_paper") in ("是", "Y", "yes", "1"):
        out["is_paper"] = "1"
    elif out.get("is_paper") in ("否", "N", "no", "0", ""):
        out["is_paper"] = "0"
    return out


def validate_contract_row(row: dict[str, Any]) -> tuple[list[str], bool]:
    """Return ``(fatal_errors, is_shell)`` for one internal row (G1/G2 inputs)."""
    fatal: list[str] = []
    title = str(row.get("title", "") or "").strip()
    url = str(row.get("url", "") or "").strip()
    event_date = str(row.get("event_date", "") or "").strip()
    core_subject = str(row.get("core_subject", "") or "").strip()
    board = str(row.get("board", "") or "").strip()

    if len(title) < 6:
        fatal.append("标题缺失或过短")
    if not url.startswith(("http://", "https://")):
        fatal.append("链接非 http(s)")
    if not _DATE_RE.match(event_date):
        fatal.append("日期非 YYYY-MM-DD")
    if not core_subject:
        fatal.append("核心主体为空")
    if not board:
        fatal.append("板块为空")
    grade = str(row.get("grade", "") or "").strip().upper()
    if grade and grade not in {"A", "B"}:
        fatal.append("信源等级非 A/B")
    region = str(row.get("region", "") or "").strip()
    if _REGION_ENUM and region and region not in _REGION_ENUM:
        fatal.append(f"地区值非法:{region}")
    if _BOARD_ENUM and board and board not in _BOARD_ENUM:
        fatal.append(f"板块值非法:{board}")

    summary = str(row.get("summary", "") or "").strip()
    full_text = str(row.get("full_text", "") or "").strip()
    # shell (G2): 摘要过短且无全文可补 (§10.8)
    is_shell = len(summary) < 60 and len(full_text) < 200
    return fatal, is_shell


def load_contract_csv(path: Path | str) -> list[dict[str, Any]]:
    """Read a 14-column CSV (utf-8-sig) into internal rows via the alias table."""
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for raw in reader:
            rows.append(from_contract_row(raw or {}))
    return rows


def write_contract_csv(rows: list[dict[str, Any]], path: Path | str) -> int:
    """Write internal rows as the 14-column contract CSV (utf-8-sig for Excel)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    all_cols = CONTRACT_COLUMNS + OPTIONAL_COLUMNS
    n = 0
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=all_cols, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(to_contract_row(row))
            n += 1
    return n
