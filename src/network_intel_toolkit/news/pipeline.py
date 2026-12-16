"""Pipeline orchestration: window → collect → filter → enrich → gates → report.

The whole flow mirrors methodology §14 (执行清单): three discovery paths can
run in any order because everything converges on the same internal row shape,
and the load layer refuses to proceed past a failing gate.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .config import NewsConfig, load_config
from .contract import load_contract_csv, set_enums, validate_contract_row, write_contract_csv
from .digest import render_closeout, render_digest
from .enrich import LLMClient, enrich_rows
from .fetch import SourceResult, Transport, collect_source, default_transport
from .filter import filter_rows
from .store import GateError, NewsStore
from .window import BatchWindow, compute_window

__all__ = ["PipelineReport", "run_pipeline"]

_WEEKDAYS = "一二三四五六日"


@dataclass
class PipelineReport:
    window: BatchWindow
    started_at: str = ""
    wall_clock: str = ""
    sources: dict[str, Any] = field(default_factory=dict)
    funnel: dict[str, int] = field(default_factory=dict)
    enrich: dict[str, int] = field(default_factory=dict)
    contract: dict[str, int] = field(default_factory=dict)
    ingest: dict[str, Any] = field(default_factory=dict)
    tracks: dict[str, int] = field(default_factory=dict)
    selfcheck: dict[str, Any] = field(default_factory=dict)
    gate_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": {
                "date": self.window.date,
                "weekday": "周" + _WEEKDAYS[date.fromisoformat(self.window.date).weekday()],
                "batch": self.window.batch,
                "window_from": self.window.window_from,
                "window_to": self.window.window_to,
                "batch_id": self.window.batch_id,
            },
            "started_at": self.started_at,
            "wall_clock": self.wall_clock,
            "sources": {
                k: {"status": v.status, "note": v.note, "rows": len(v.rows), "stats": v.stats, "discovered_feed": v.discovered_feed}
                for k, v in self.sources.items()
            },
            "funnel": self.funnel,
            "enrich": self.enrich,
            "contract": self.contract,
            "ingest": self.ingest,
            "tracks": self.tracks,
            "selfcheck": self.selfcheck,
            "gate_error": self.gate_error,
        }

    def closeout(self) -> str:
        return render_closeout(self.to_dict())


def _annotate_track(rows: list[dict[str, Any]], source_name: str) -> None:
    for row in rows:
        if not row.get("crawler_track"):
            row["crawler_track"] = f"爬站-{source_name}"[:20]


def run_pipeline(
    *,
    sources_path: Path | str | None = None,
    words_path: Path | str | None = None,
    db_path: Path | str = "news.db",
    day: str | None = None,
    batch: str = "2300",
    region: str = "all",
    apply: bool = False,
    workdir: Path | str | None = None,
    transport: Transport | None = None,
    llm: LLMClient | None = None,
    use_llm: bool = True,
    max_shells: int = 5,
    extra_rows: list[dict[str, Any]] | None = None,
) -> PipelineReport:
    """Run the full collect→filter→enrich→ingest pipeline for one batch window.

    ``extra_rows`` lets callers merge additional contract CSVs (e.g. the 12-route
    LLM sub-agent outputs) into the same batch — they pass the same gates.
    """
    t0 = time.monotonic()
    cfg: NewsConfig = load_config(sources_path, words_path)
    set_enums(cfg.words.board_keys, cfg.words.regions)
    start_day = day or datetime.now().strftime("%Y-%m-%d")
    window = compute_window(start_day, batch)
    report = PipelineReport(window=window, started_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    get = transport or default_transport()

    # ---- discovery -------------------------------------------------------
    all_rows: list[dict[str, Any]] = []
    for src in cfg.sources_for(region):
        res: SourceResult = collect_source(src, window, get)
        report.sources[src.name] = res
        _annotate_track(res.rows, src.name)
        all_rows.extend(res.rows)

    # external contract CSVs (12-route outputs etc.) merge in before judgment
    if extra_rows:
        for row in extra_rows:
            row.setdefault("crawler_track", "外部-未标")
            row.setdefault("source", row.get("source_name", "外部"))
            row.setdefault("grade", row.get("grade", "B"))
        all_rows.extend(extra_rows)

    # ---- judgment --------------------------------------------------------
    report.funnel = filter_rows(all_rows, cfg.words)
    report.funnel["input"] = len(all_rows)
    for row in all_rows:
        row["_t0_hits"] = row.get("_t0_hits") or []

    judged = [r for r in all_rows if r.get("decision") != "reject"]

    # ---- enrich ----------------------------------------------------------
    client = llm or (LLMClient.from_env() if use_llm else None)
    report.enrich = enrich_rows(judged, cfg.words, client)

    # ---- contract + gates ------------------------------------------------
    fatal = 0
    for row in judged:
        errs, _ = validate_contract_row(row)
        if errs:
            fatal += 1
    report.contract = {"judged": len(judged), "fatal_preview": fatal}

    store = NewsStore(db_path, dedup_key=getattr(cfg, "dedup_key", "title_date"))
    try:
        try:
            report.ingest = store.ingest(
                judged,
                apply=apply,
                batch_id=window.batch_id,
                max_shells=max_shells,
            )
        except GateError as exc:
            report.gate_error = str(exc)
            report.ingest = {"gate": exc.gate, "error": str(exc), "apply": apply}

        # tracks distribution over what is actually in the DB for this batch
        tracks = store.conn.execute(
            "SELECT crawler_track, COUNT(*) AS c FROM news_events WHERE batch_id = ? GROUP BY crawler_track",
            (window.batch_id,),
        ).fetchall()
        report.tracks = {r["crawler_track"]: r["c"] for r in tracks}

        report.selfcheck = store.selfcheck(
            window_from=window.window_from,
            window_to=window.window_to,
            expected_sources=[s.name for s in cfg.sources_for(region)] if apply else None,
        )

        # ---- artifacts ---------------------------------------------------
        if workdir:
            wd = Path(workdir)
            wd.mkdir(parents=True, exist_ok=True)
            write_contract_csv(judged, wd / f"candidates_{window.batch_id}.csv")
            if apply and report.ingest.get("written"):
                recent = store.recent(since=window.window_from, until=window.window_to)
                digest = render_digest(
                    [
                        {
                            **r,
                            "source_name": r.get("source_name"),
                            "source_grade": r.get("source_grade"),
                            "source_url": r.get("source_url"),
                        }
                        for r in recent
                    ],
                    title=f"行业动态 {window.date}（{window.batch} 批）",
                    window=f"{window.window_from} ~ {window.window_to}",
                )
                (wd / f"digest_{window.batch_id}.md").write_text(digest, encoding="utf-8")
    finally:
        store.close()

    report.wall_clock = f"{time.monotonic() - t0:.1f}s"
    return report


def ingest_contract_csv(
    csv_path: Path | str,
    *,
    db_path: Path | str = "news.db",
    words_path: Path | str | None = None,
    apply: bool = False,
    batch_id: str = "csv",
    max_shells: int = 5,
) -> dict[str, Any]:
    """Ingest an externally produced 14-column CSV (12-route / manual) through the gates."""
    from .config import load_words
    from .config import default_config_dir

    words = load_words(words_path) if words_path else load_words(default_config_dir() / "words.toml")
    set_enums(words.board_keys, words.regions)
    rows = load_contract_csv(csv_path)
    for row in rows:
        row.setdefault("decision", "grey")
        row.setdefault("filter_note", "csv_import")
    judged = [r for r in rows if r.get("decision") != "reject"]
    enrich_rows(judged, words, None)
    store = NewsStore(db_path)
    try:
        return store.ingest(judged, apply=apply, batch_id=batch_id, max_shells=max_shells)
    finally:
        store.close()
