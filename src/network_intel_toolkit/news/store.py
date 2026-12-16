"""Load layer: SQLite table + unique dedup index + five gates (methodology §10/§11).

Gates (any failure raises ``GateError`` with the gate id — never silent):

* G1 candidate check — fatal rows are dropped and counted.
* G2 shell guard — shells / too-short summaries without body > max_shells → stop.
* G3 non-empty — zero compliant rows → stop.
* G4 write — written must equal the fresh set, otherwise stop with the gap.
* G5 reconcile — row count after write must equal the pre-write ``id`` delta.

Reconciliation always compares *increments* over the id high-water mark,
never absolute date totals (§10.10).
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .contract import validate_contract_row

__all__ = ["GateError", "NewsStore", "dedup_hash"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS news_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    core_subject TEXT NOT NULL DEFAULT '',
    board TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL,
    origin_url TEXT,
    event_date TEXT NOT NULL,
    retrieved_date TEXT NOT NULL,
    summary TEXT,
    full_text TEXT,
    source_name TEXT,
    source_grade TEXT,
    region TEXT,
    keywords TEXT,
    score INTEGER DEFAULT 0,
    is_paper INTEGER DEFAULT 0,
    doi TEXT,
    crawler_track TEXT,
    date_source TEXT,
    date_precision TEXT,
    out_of_window TEXT DEFAULT '',
    warnings TEXT,
    filter_note TEXT,
    language TEXT,
    batch_id TEXT,
    collected_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_event_date ON news_events(event_date);
CREATE INDEX IF NOT EXISTS idx_news_board ON news_events(board);
CREATE INDEX IF NOT EXISTS idx_news_source ON news_events(source_name);
CREATE INDEX IF NOT EXISTS idx_news_track ON news_events(crawler_track);
"""

_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)


class GateError(RuntimeError):
    """Raised when an ingest gate fails; carries the gate id (G1..G5)."""

    def __init__(self, gate: str, message: str) -> None:
        super().__init__(f"[{gate}] {message}")
        self.gate = gate


def _norm(text: str) -> str:
    return _PUNCT_RE.sub("", (text or "").casefold())


def dedup_hash(title: str, event_date: str, core_subject: str = "", key: str = "title_date") -> str:
    """Dedup key.

    Default ``title_date`` = norm(title)+event_date — chosen because
    ``core_subject`` wording is unstable across producers (§9.3: the same page
    was extracted with 6 different subjects, defeating a subject-based key).
    ``subject_title`` keeps the legacy methodology basis for compatibility.
    """
    if key == "subject_title":
        basis = _norm(core_subject) + "|" + _norm(title)
    else:
        basis = _norm(title) + "|" + (event_date or "")
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class NewsStore:
    def __init__(self, db_path: Path | str = ":memory:", dedup_key: str = "title_date") -> None:
        self.db_path = str(db_path)
        self.dedup_key = dedup_key
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "NewsStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ gates

    def ingest(
        self,
        rows: Iterable[dict[str, Any]],
        *,
        apply: bool = False,
        batch_id: str = "",
        max_shells: int = 5,
        retrieved_date: str = "",
        today: str = "",
    ) -> dict[str, Any]:
        """Run G1→G5. Dry-run (apply=False) stops after G3 counting."""
        retrieved_date = retrieved_date or datetime.now(timezone.utc).date().isoformat()
        rows = list(rows)
        report: dict[str, Any] = {
            "input": len(rows),
            "g1_dropped": 0,
            "g1_reasons": {},
            "shells": 0,
            "compliant": 0,
            "dups": 0,
            "fresh": 0,
            "written": 0,
            "skipped_existing": 0,
            "reconciled": None,
            "apply": apply,
            "gate": None,
        }

        # G1: candidate check — fatal rows never enter the DB
        # shells are rejected too (不变量三: 空壳入库比不入库更坏 — they would
        # occupy the dedup key and permanently block the legitimate re-fetch)
        kept: list[dict[str, Any]] = []
        for row in rows:
            fatal, is_shell = validate_contract_row(row)
            if fatal:
                report["g1_dropped"] += 1
                for reason in fatal:
                    report["g1_reasons"][reason] = report["g1_reasons"].get(reason, 0) + 1
                continue
            if is_shell:
                report["shells"] += 1
                report.setdefault("shell_rows", [])
                if len(report["shell_rows"]) < 10:
                    report["shell_rows"].append(str(row.get("title", ""))[:60])
                continue
            kept.append(row)

        # G2: shell guard — > max_shells means a whole route's field generation broke
        # (阈值不要为了让数据先落库而放宽, §16.3)
        if report["shells"] > max_shells:
            report["gate"] = "G2"
            raise GateError(
                "G2",
                f"shells/short-summaries={report['shells']} > max_shells={max_shells};退回该路剔除后重跑，不要放宽阈值",
            )

        # G3: non-empty
        report["compliant"] = len(kept)
        if report["compliant"] == 0:
            report["gate"] = "G3"
            raise GateError("G3", "no compliant rows (干跑合规数 == 0)")

        # classify against the DB (unique index is the final arbiter, §9.2.2)
        existing = {r[0] for r in self.conn.execute("SELECT dedup_hash FROM news_events")}
        seen_batch: set[str] = set()
        fresh: list[dict[str, Any]] = []
        for row in kept:
            h = dedup_hash(row.get("title", ""), row.get("event_date", ""), row.get("core_subject", ""), self.dedup_key)
            if h in existing:
                report["skipped_existing"] += 1
                continue
            if h in seen_batch:
                report["dups"] += 1
                continue
            seen_batch.add(h)
            row["_hash"] = h
            fresh.append(row)
        report["fresh"] = len(fresh)

        if not apply:
            return report

        # G4: real write
        before = self.conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM news_events").fetchone()["m"]
        now = _utcnow()
        written = 0
        for row in fresh:
            try:
                self.conn.execute(
                    """INSERT INTO news_events (
                        dedup_hash, title, core_subject, board, source_url, origin_url,
                        event_date, retrieved_date, summary, full_text, source_name, source_grade,
                        region, keywords, score, is_paper, doi, crawler_track, date_source,
                        date_precision, out_of_window, warnings, filter_note, language, batch_id,
                        collected_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        row["_hash"],
                        row.get("title", ""),
                        row.get("core_subject", ""),
                        row.get("board", ""),
                        row.get("url", ""),
                        row.get("origin_url") or None,
                        row.get("event_date", ""),
                        retrieved_date,
                        row.get("summary", ""),
                        row.get("full_text") or row.get("body", ""),
                        row.get("source", ""),
                        row.get("grade", ""),
                        row.get("region", ""),
                        row.get("keywords", ""),
                        int(row.get("score", 0) or 0),
                        1 if str(row.get("is_paper", "")).lower() in {"1", "true", "是", "yes"} else 0,
                        row.get("doi", "") or None,
                        (row.get("crawler_track") or row.get("source", ""))[:20],
                        row.get("date_source", ""),
                        row.get("date_precision", ""),
                        row.get("out_of_window", ""),
                        row.get("warnings", ""),
                        row.get("filter_note", ""),
                        row.get("language", ""),
                        batch_id,
                        now,
                    ),
                )
                written += 1
            except sqlite3.IntegrityError:
                report["skipped_existing"] += 1
        self.conn.commit()
        report["written"] = written
        if written < len(fresh):
            report["gate"] = "G4"
            raise GateError("G4", f"written {written} < fresh {len(fresh)} (整批如实报缺口，不看单批返回值)")

        # G5: reconcile by increment over the pre-write id high-water mark
        after = self.conn.execute("SELECT COUNT(*) AS c FROM news_events WHERE id > ?", (before,)).fetchone()["c"]
        report["reconciled"] = after
        if after != written:
            report["gate"] = "G5"
            raise GateError("G5", f"COUNT(id>{before})={after} != written={written}")
        return report

    # ------------------------------------------------------------------ cleanup

    def cleanup_duplicates(self, *, apply: bool = False) -> dict[str, Any]:
        """Safe-duplicate removal per §9.3: same URL+date+title, identical body."""
        rows = self.conn.execute(
            """
            SELECT source_url, event_date, title, COUNT(*) AS n,
                   COUNT(DISTINCT COALESCE(full_text,'')) AS bodies,
                   MIN(id) AS keep_id
            FROM news_events
            GROUP BY source_url, event_date, title
            HAVING COUNT(*) > 1 AND COUNT(DISTINCT COALESCE(full_text,'')) = 1
                   AND MAX(LENGTH(COALESCE(full_text,''))) > 0
            """
        ).fetchall()
        total_extra = sum(r["n"] - 1 for r in rows)
        if apply and rows:
            for r in rows:
                self.conn.execute(
                    "DELETE FROM news_events WHERE source_url=? AND event_date=? AND title=? AND id != ?",
                    (r["source_url"], r["event_date"], r["title"], r["keep_id"]),
                )
            self.conn.commit()
        return {"groups": len(rows), "removed": total_extra if apply else 0, "would_remove": total_extra, "apply": apply}

    # ------------------------------------------------------------------ retrieval

    def search(
        self,
        query: str = "",
        *,
        days: int | None = None,
        since: str | None = None,
        board: str | None = None,
        grade: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM news_events WHERE 1=1"
        params: list[Any] = []
        if query:
            like = f"%{query}%"
            sql += " AND (title LIKE ? OR core_subject LIKE ? OR keywords LIKE ? OR summary LIKE ?)"
            params.extend([like, like, like, like])
        if days is not None:
            sql += " AND event_date >= date('now', ?)"
            params.append(f"-{int(days)} day")
        if since:
            sql += " AND event_date >= ?"
            params.append(since)
        if board:
            sql += " AND board = ?"
            params.append(board)
        if grade:
            sql += " AND source_grade = ?"
            params.append(grade.upper())
        sql += " ORDER BY event_date DESC, score DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.conn.execute(sql, params)]

    def recent(self, *, since: str, until: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        until = until or "9999-12-31"
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM news_events WHERE event_date >= ? AND event_date <= ? ORDER BY event_date DESC, score DESC LIMIT ?",
                (since, until, int(limit)),
            )
        ]

    def counts(self) -> dict[str, int]:
        c = self.conn.execute("SELECT COUNT(*) AS c FROM news_events").fetchone()["c"]
        return {"total": c}

    # ------------------------------------------------------------------ selfcheck

    def selfcheck(
        self,
        *,
        window_from: str | None = None,
        window_to: str | None = None,
        expected_min: int | None = None,
        expected_max: int | None = None,
        expected_sources: list[str] | None = None,
    ) -> dict[str, Any]:
        """Post-run checks that make '跑成了 vs 跑空了' distinguishable (§4.4)."""
        checks: list[dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str, level: str = "FAIL") -> None:
            checks.append({"name": name, "ok": ok, "detail": detail, "level": level if not ok else "OK"})

        n_oow = self.conn.execute(
            "SELECT COUNT(*) AS c FROM news_events WHERE COALESCE(out_of_window,'') != ''"
        ).fetchone()["c"]
        add("out_of_window 全空", n_oow == 0, f"{n_oow} 条超窗标记" if n_oow else "0 条")

        total = self.counts()["total"]
        if window_from:
            out_of_range = self.conn.execute(
                "SELECT COUNT(*) AS c FROM news_events WHERE event_date < ? OR event_date > ?",
                (window_from, window_to or "9999-12-31"),
            ).fetchone()["c"]
            add("event_date 落在窗口内", out_of_range == 0, f"{out_of_range} 条越界")

        if expected_min is not None or expected_max is not None:
            lo = expected_min if expected_min is not None else 0
            hi = expected_max if expected_max is not None else 10**9
            ok = lo <= total <= hi
            add("总量在基线区间", ok, f"total={total} expected=[{lo},{hi}]" + ("；远超上限先怀疑窗口失效" if total > hi else "；不足下限查 --from/信源" if total < lo else ""))

        empty_board = self.conn.execute("SELECT COUNT(*) AS c FROM news_events WHERE board=''").fetchone()["c"]
        add("板块非空", empty_board == 0, f"{empty_board} 条空板块")

        empty_subject = self.conn.execute("SELECT COUNT(*) AS c FROM news_events WHERE core_subject=''").fetchone()["c"]
        add("核心主体非空", empty_subject == 0, f"{empty_subject} 条空主体")

        # date concentration: everything landing on one day = date source broken (§4.4)
        top = self.conn.execute(
            "SELECT event_date, COUNT(*) AS c FROM news_events GROUP BY event_date ORDER BY c DESC LIMIT 1"
        ).fetchone()
        if top and total > 0:
            share = top["c"] / total
            add(
                "event_date 分布不集中于单日",
                share <= 0.8,
                f"最大单日 {top['event_date']} 占 {share:.0%}",
                level="WARN",
            )

        zero_sources: list[str] = []
        if expected_sources:
            live = {r["source_name"] for r in self.conn.execute("SELECT DISTINCT source_name FROM news_events")}
            zero_sources = [s for s in expected_sources if s not in live]
            add(
                "在采站都有产出",
                not zero_sources,
                ("0 条的源: " + ", ".join(zero_sources)) if zero_sources else f"{len(expected_sources)} 个源均有产出",
                level="WARN",
            )

        dup_url_groups = self.conn.execute(
            """
            SELECT COUNT(*) AS c FROM (
                SELECT source_url FROM news_events GROUP BY source_url, event_date, title HAVING COUNT(*) > 1
            )
            """
        ).fetchone()["c"]
        add("同 URL+日期+标题 重复组", dup_url_groups == 0, f"{dup_url_groups} 组（可用 cleanup_duplicates 处理）", level="WARN")

        ok = all(c["ok"] for c in checks if c["level"] == "FAIL")
        return {"ok": ok, "checks": checks, "total": total, "zero_sources": zero_sources}
