"""SQLite evidence, entity, event, claim, candidate, analysis, and audit ledger."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .models import utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY,
    core_entity_id TEXT NOT NULL,
    core_name TEXT NOT NULL,
    core_type TEXT NOT NULL,
    jurisdiction TEXT,
    research_objective TEXT NOT NULL,
    time_range_json TEXT,
    allowed_source_classes_json TEXT NOT NULL,
    max_rounds INTEGER NOT NULL DEFAULT 5,
    current_round INTEGER NOT NULL DEFAULT 0,
    tool_call_budget INTEGER NOT NULL DEFAULT 100,
    tool_calls_used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entities (
    case_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    short_name TEXT,
    display_note TEXT,
    role_tags_json TEXT NOT NULL DEFAULT '[]',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    identifiers_json TEXT NOT NULL DEFAULT '[]',
    jurisdiction TEXT,
    domain TEXT,
    resolution_status TEXT NOT NULL DEFAULT 'unresolved',
    resolution_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    is_core INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (case_id, entity_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS sources (
    case_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    title TEXT,
    publisher TEXT,
    source_class TEXT,
    source_type TEXT,
    published_at TEXT,
    event_date TEXT,
    retrieved_at TEXT NOT NULL,
    language TEXT,
    jurisdiction TEXT,
    mime_type TEXT,
    source_family_id TEXT,
    content_hash TEXT,
    access_status TEXT NOT NULL,
    reliability_class TEXT NOT NULL DEFAULT 'unknown',
    text_content TEXT,
    segments_json TEXT NOT NULL DEFAULT '[]',
    tables_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (case_id, source_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS evidence (
    case_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    quote_or_excerpt TEXT NOT NULL,
    locator TEXT NOT NULL,
    support_type TEXT NOT NULL DEFAULT 'supports',
    extraction_method TEXT NOT NULL,
    extraction_agent TEXT NOT NULL,
    extracted_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (case_id, evidence_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS events (
    case_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    title TEXT NOT NULL,
    event_date TEXT,
    valid_from TEXT,
    valid_to TEXT,
    location TEXT,
    description TEXT,
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    PRIMARY KEY (case_id, event_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS claims (
    case_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    subject_entity_id TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object_entity_id TEXT,
    event_id TEXT,
    role TEXT,
    claim_status TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    valid_from TEXT,
    valid_to TEXT,
    event_date TEXT,
    published_at TEXT,
    independent_source_families_json TEXT NOT NULL DEFAULT '[]',
    counter_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    limitations_json TEXT NOT NULL DEFAULT '[]',
    confidence_label TEXT,
    numeric_value REAL,
    unit TEXT,
    currency TEXT,
    direction_note TEXT,
    source_claim_type TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (case_id, claim_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS candidate_links (
    case_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    source_entity_id TEXT NOT NULL,
    target_entity_id TEXT NOT NULL,
    candidate_relation_types_json TEXT NOT NULL DEFAULT '[]',
    algorithm_scores_json TEXT NOT NULL DEFAULT '{}',
    triggering_paths_json TEXT NOT NULL DEFAULT '[]',
    search_questions_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (case_id, candidate_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS verifications (
    case_id TEXT NOT NULL,
    verification_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    recommended_status TEXT NOT NULL,
    independent_source_families_json TEXT NOT NULL DEFAULT '[]',
    supporting_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    contradicting_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    can_prove TEXT NOT NULL,
    cannot_prove TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    verified_at TEXT NOT NULL,
    PRIMARY KEY (case_id, verification_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS analysis_runs (
    case_id TEXT NOT NULL,
    analysis_run_id TEXT NOT NULL,
    algorithms_json TEXT NOT NULL,
    projection_json TEXT NOT NULL,
    results_json TEXT NOT NULL,
    reliability TEXT NOT NULL,
    limitations_json TEXT NOT NULL DEFAULT '[]',
    extras_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    PRIMARY KEY (case_id, analysis_run_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS gaps (
    case_id TEXT NOT NULL,
    gap_id TEXT NOT NULL,
    gap_type TEXT NOT NULL,
    severity REAL NOT NULL,
    description TEXT NOT NULL,
    target_entity_ids_json TEXT NOT NULL DEFAULT '[]',
    target_event_id TEXT,
    target_claim_id TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    PRIMARY KEY (case_id, gap_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS frontier_tasks (
    case_id TEXT NOT NULL,
    frontier_task_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    priority_score REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    task_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (case_id, frontier_task_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS round_metrics (
    case_id TEXT NOT NULL,
    round_number INTEGER NOT NULL,
    new_entities INTEGER NOT NULL DEFAULT 0,
    new_events INTEGER NOT NULL DEFAULT 0,
    new_verified_claims INTEGER NOT NULL DEFAULT 0,
    new_supported_claims INTEGER NOT NULL DEFAULT 0,
    new_sources INTEGER NOT NULL DEFAULT 0,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (case_id, round_number),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS graph_snapshots (
    case_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    label TEXT NOT NULL,
    round_number INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (case_id, snapshot_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    case_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (case_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS search_logs (
    case_id TEXT NOT NULL,
    search_id TEXT NOT NULL,
    round_id TEXT,
    frontier_task_id TEXT,
    source_classes_json TEXT NOT NULL,
    queries_json TEXT NOT NULL,
    result_count INTEGER NOT NULL,
    uncovered_classes_json TEXT NOT NULL DEFAULT '[]',
    executed_at TEXT NOT NULL,
    PRIMARY KEY (case_id, search_id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    activity_id TEXT PRIMARY KEY,
    case_id TEXT,
    tool_name TEXT NOT NULL,
    agent_id TEXT NOT NULL DEFAULT 'mcp-client',
    input_hash TEXT NOT NULL,
    input_summary TEXT NOT NULL,
    status TEXT NOT NULL,
    result_id TEXT,
    executed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sources_canonical ON sources(case_id, canonical_url);
CREATE INDEX IF NOT EXISTS idx_evidence_source ON evidence(case_id, source_id);
CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(case_id, claim_status);
CREATE INDEX IF NOT EXISTS idx_claims_subject ON claims(case_id, subject_entity_id);
CREATE INDEX IF NOT EXISTS idx_claims_event ON claims(case_id, event_id);
CREATE INDEX IF NOT EXISTS idx_audit_case ON audit_log(case_id, executed_at);
"""


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    return json.loads(raw)


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, sort_keys=True)


class SQLiteLedger:
    """Thread-safe SQLite repository storing all Network Intelligence Toolkit records."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(SCHEMA_SQL)
            # Lightweight idempotent migrations for existing v0.1.0 DBs.
            self._ensure_columns("analysis_runs", [("extras_json", "TEXT NOT NULL DEFAULT '{}'")])
            self._ensure_columns(
                "entities",
                [
                    ("short_name", "TEXT"),
                    ("display_note", "TEXT"),
                    ("role_tags_json", "TEXT NOT NULL DEFAULT '[]'"),
                ],
            )
            self._ensure_columns(
                "claims",
                [
                    ("numeric_value", "REAL"),
                    ("unit", "TEXT"),
                    ("currency", "TEXT"),
                    ("direction_note", "TEXT"),
                    ("source_claim_type", "TEXT"),
                    ("notes", "TEXT"),
                ],
            )
            self._conn.commit()

    def _ensure_columns(self, table: str, specs: list[tuple[str, str]]) -> None:
        existing = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col, ddl in specs:
            if col not in existing:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Cases
    # ------------------------------------------------------------------
    def create_case(self, record: dict[str, Any]) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cases (
                    case_id, core_entity_id, core_name, core_type, jurisdiction,
                    research_objective, time_range_json, allowed_source_classes_json,
                    max_rounds, current_round, tool_call_budget, tool_calls_used,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["case_id"],
                    record["core_entity_id"],
                    record["core_name"],
                    record["core_type"],
                    record.get("jurisdiction"),
                    record["research_objective"],
                    _dumps(record.get("time_range")) if record.get("time_range") else None,
                    _dumps(record["allowed_source_classes"]),
                    int(record.get("max_rounds", 5)),
                    int(record.get("current_round", 0)),
                    int(record.get("tool_call_budget", 100)),
                    int(record.get("tool_calls_used", 0)),
                    now,
                    now,
                ),
            )
            self._conn.commit()

    def get_case(self, case_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM cases WHERE case_id = ?", (case_id,)).fetchone()
        if not row:
            return None
        return {
            "case_id": row["case_id"],
            "core_entity_id": row["core_entity_id"],
            "core_name": row["core_name"],
            "core_type": row["core_type"],
            "jurisdiction": row["jurisdiction"],
            "research_objective": row["research_objective"],
            "time_range": _loads(row["time_range_json"], None),
            "allowed_source_classes": _loads(row["allowed_source_classes_json"], []),
            "max_rounds": row["max_rounds"],
            "current_round": row["current_round"],
            "tool_call_budget": row["tool_call_budget"],
            "tool_calls_used": row["tool_calls_used"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def increment_tool_calls(self, case_id: str, delta: int = 1) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE cases SET tool_calls_used = tool_calls_used + ?, updated_at = ? WHERE case_id = ?",
                (delta, utc_now_iso(), case_id),
            )
            self._conn.commit()

    def set_current_round(self, case_id: str, round_number: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE cases SET current_round = ?, updated_at = ? WHERE case_id = ?",
                (round_number, utc_now_iso(), case_id),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Entities
    # ------------------------------------------------------------------
    def upsert_entity(self, case_id: str, ent: dict[str, Any], *, commit: bool = True) -> bool:
        """Insert or update an entity. Returns True if newly inserted."""
        now = utc_now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT is_core, entity_type, created_at FROM entities WHERE case_id = ? AND entity_id = ?",
                (case_id, ent["entity_id"]),
            ).fetchone()
            if existing:
                # Preserve immutable core flag and entity_type for the fixed core node.
                is_core = existing["is_core"]
                entity_type = existing["entity_type"] if is_core else ent.get("entity_type", existing["entity_type"])
                self._conn.execute(
                    """
                    UPDATE entities SET
                        entity_type = ?, canonical_name = ?, short_name = ?,
                        display_note = ?, role_tags_json = ?, aliases_json = ?,
                        identifiers_json = ?, jurisdiction = ?, domain = ?,
                        resolution_status = ?, resolution_evidence_ids_json = ?,
                        metadata_json = ?, updated_at = ?
                    WHERE case_id = ? AND entity_id = ?
                    """,
                    (
                        entity_type,
                        ent["canonical_name"],
                        ent.get("short_name"),
                        ent.get("display_note"),
                        _dumps(ent.get("role_tags", [])),
                        _dumps(ent.get("aliases", [])),
                        _dumps(ent.get("identifiers", [])),
                        ent.get("jurisdiction"),
                        ent.get("domain"),
                        ent.get("resolution_status", "unresolved"),
                        _dumps(ent.get("resolution_evidence_ids", [])),
                        _dumps(ent.get("metadata", {})),
                        now,
                        case_id,
                        ent["entity_id"],
                    ),
                )
                if commit:
                    self._conn.commit()
                return False
            self._conn.execute(
                """
                INSERT INTO entities (
                    case_id, entity_id, entity_type, canonical_name, short_name,
                    display_note, role_tags_json, aliases_json,
                    identifiers_json, jurisdiction, domain, resolution_status,
                    resolution_evidence_ids_json, is_core, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    ent["entity_id"],
                    ent["entity_type"],
                    ent["canonical_name"],
                    ent.get("short_name"),
                    ent.get("display_note"),
                    _dumps(ent.get("role_tags", [])),
                    _dumps(ent.get("aliases", [])),
                    _dumps(ent.get("identifiers", [])),
                    ent.get("jurisdiction"),
                    ent.get("domain"),
                    ent.get("resolution_status", "unresolved"),
                    _dumps(ent.get("resolution_evidence_ids", [])),
                    1 if ent.get("is_core") else 0,
                    _dumps(ent.get("metadata", {})),
                    now,
                    now,
                ),
            )
            if commit:
                self._conn.commit()
            return True

    def list_entities(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM entities WHERE case_id = ? ORDER BY is_core DESC, created_at ASC",
                (case_id,),
            ).fetchall()
        return [self._row_to_entity(r) for r in rows]

    def get_entity(self, case_id: str, entity_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM entities WHERE case_id = ? AND entity_id = ?",
                (case_id, entity_id),
            ).fetchone()
        return self._row_to_entity(row) if row else None

    @staticmethod
    def _row_to_entity(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        return {
            "entity_id": row["entity_id"],
            "entity_type": row["entity_type"],
            "canonical_name": row["canonical_name"],
            "short_name": row["short_name"] if "short_name" in keys else None,
            "display_note": row["display_note"] if "display_note" in keys else None,
            "role_tags": _loads(row["role_tags_json"], []) if "role_tags_json" in keys else [],
            "aliases": _loads(row["aliases_json"], []),
            "identifiers": _loads(row["identifiers_json"], []),
            "jurisdiction": row["jurisdiction"],
            "domain": row["domain"],
            "resolution_status": row["resolution_status"],
            "resolution_evidence_ids": _loads(row["resolution_evidence_ids_json"], []),
            "is_core": bool(row["is_core"]),
            "metadata": _loads(row["metadata_json"], {}),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ------------------------------------------------------------------
    # Sources
    # ------------------------------------------------------------------
    def upsert_source(self, case_id: str, src: dict[str, Any], *, commit: bool = True) -> bool:
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM sources WHERE case_id = ? AND source_id = ?",
                (case_id, src["source_id"]),
            ).fetchone()
            params = (
                src["url"],
                src["canonical_url"],
                src.get("title"),
                src.get("publisher"),
                src.get("source_class"),
                src.get("source_type"),
                src.get("published_at"),
                src.get("event_date"),
                src.get("retrieved_at") or utc_now_iso(),
                src.get("language"),
                src.get("jurisdiction"),
                src.get("mime_type"),
                src.get("source_family_id"),
                src.get("content_hash"),
                src.get("access_status", "public"),
                src.get("reliability_class", "unknown"),
                src.get("text_content"),
                _dumps(src.get("segments", [])),
                _dumps(src.get("tables", [])),
                _dumps(src.get("metadata", {})),
            )
            if existing:
                self._conn.execute(
                    """
                    UPDATE sources SET
                        url = ?, canonical_url = ?, title = ?, publisher = ?,
                        source_class = ?, source_type = ?, published_at = ?, event_date = ?,
                        retrieved_at = ?, language = ?, jurisdiction = ?, mime_type = ?,
                        source_family_id = ?, content_hash = ?, access_status = ?,
                        reliability_class = ?, text_content = ?, segments_json = ?,
                        tables_json = ?, metadata_json = ?
                    WHERE case_id = ? AND source_id = ?
                    """,
                    params + (case_id, src["source_id"]),
                )
                if commit:
                    self._conn.commit()
                return False
            self._conn.execute(
                """
                INSERT INTO sources (
                    case_id, source_id, url, canonical_url, title, publisher,
                    source_class, source_type, published_at, event_date, retrieved_at,
                    language, jurisdiction, mime_type, source_family_id, content_hash,
                    access_status, reliability_class, text_content, segments_json,
                    tables_json, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (case_id, src["source_id"]) + params,
            )
            if commit:
                self._conn.commit()
            return True

    def get_source(self, case_id: str, source_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sources WHERE case_id = ? AND source_id = ?",
                (case_id, source_id),
            ).fetchone()
        return self._row_to_source(row) if row else None

    def get_source_by_canonical_url(self, case_id: str, canonical_url: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sources WHERE case_id = ? AND canonical_url = ?",
                (case_id, canonical_url),
            ).fetchone()
        return self._row_to_source(row) if row else None

    def get_sources_by_ids(self, case_id: str, source_ids: list[str], *, include_text: bool = False) -> dict[str, dict[str, Any]]:
        unique = list(dict.fromkeys(source_ids))
        if not unique:
            return {}
        placeholders = ",".join("?" for _ in unique)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM sources WHERE case_id = ? AND source_id IN ({placeholders})",
                [case_id, *unique],
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            rec = self._row_to_source(row)
            if not include_text:
                rec.pop("text_content", None)
                rec.pop("segments", None)
                rec.pop("tables", None)
            out[rec["source_id"]] = rec
        return out

    def list_sources(self, case_id: str, *, include_text: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sources WHERE case_id = ? ORDER BY retrieved_at ASC",
                (case_id,),
            ).fetchall()
        result = [self._row_to_source(r) for r in rows]
        if not include_text:
            for item in result:
                item.pop("text_content", None)
                item.pop("segments", None)
                item.pop("tables", None)
        return result

    @staticmethod
    def _row_to_source(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "source_id": row["source_id"],
            "url": row["url"],
            "canonical_url": row["canonical_url"],
            "title": row["title"],
            "publisher": row["publisher"],
            "source_class": row["source_class"],
            "source_type": row["source_type"],
            "published_at": row["published_at"],
            "event_date": row["event_date"],
            "retrieved_at": row["retrieved_at"],
            "language": row["language"],
            "jurisdiction": row["jurisdiction"],
            "mime_type": row["mime_type"],
            "source_family_id": row["source_family_id"],
            "content_hash": row["content_hash"],
            "access_status": row["access_status"],
            "reliability_class": row["reliability_class"],
            "text_content": row["text_content"],
            "segments": _loads(row["segments_json"], []),
            "tables": _loads(row["tables_json"], []),
            "metadata": _loads(row["metadata_json"], {}),
        }

    # ------------------------------------------------------------------
    # Evidence
    # ------------------------------------------------------------------
    def upsert_evidence(self, case_id: str, ev: dict[str, Any], *, commit: bool = True) -> bool:
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM evidence WHERE case_id = ? AND evidence_id = ?",
                (case_id, ev["evidence_id"]),
            ).fetchone()
            if existing:
                return False
            self._conn.execute(
                """
                INSERT INTO evidence (
                    case_id, evidence_id, source_id, quote_or_excerpt, locator,
                    support_type, extraction_method, extraction_agent,
                    extracted_at, content_hash, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    ev["evidence_id"],
                    ev["source_id"],
                    ev["quote_or_excerpt"],
                    ev["locator"],
                    ev.get("support_type", "supports"),
                    ev.get("extraction_method", "rule_based"),
                    ev.get("extraction_agent", "evidence-agent"),
                    ev.get("extracted_at") or utc_now_iso(),
                    ev["content_hash"],
                    _dumps(ev.get("metadata", {})),
                ),
            )
            if commit:
                self._conn.commit()
            return True

    def get_evidence(self, case_id: str, evidence_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM evidence WHERE case_id = ? AND evidence_id = ?",
                (case_id, evidence_id),
            ).fetchone()
        return self._row_to_evidence(row) if row else None

    def list_evidence(self, case_id: str, source_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if source_id:
                rows = self._conn.execute(
                    "SELECT * FROM evidence WHERE case_id = ? AND source_id = ? ORDER BY extracted_at ASC",
                    (case_id, source_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM evidence WHERE case_id = ? ORDER BY extracted_at ASC",
                    (case_id,),
                ).fetchall()
        return [self._row_to_evidence(r) for r in rows]

    @staticmethod
    def _row_to_evidence(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "evidence_id": row["evidence_id"],
            "source_id": row["source_id"],
            "quote_or_excerpt": row["quote_or_excerpt"],
            "locator": row["locator"],
            "support_type": row["support_type"],
            "extraction_method": row["extraction_method"],
            "extraction_agent": row["extraction_agent"],
            "extracted_at": row["extracted_at"],
            "content_hash": row["content_hash"],
            "metadata": _loads(row["metadata_json"], {}),
        }

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    def upsert_event(self, case_id: str, evt: dict[str, Any], *, commit: bool = True) -> bool:
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM events WHERE case_id = ? AND event_id = ?",
                (case_id, evt["event_id"]),
            ).fetchone()
            if existing:
                self._conn.execute(
                    """
                    UPDATE events SET
                        event_type = ?, title = ?, event_date = ?, valid_from = ?,
                        valid_to = ?, location = ?, description = ?,
                        evidence_ids_json = ?, metadata_json = ?
                    WHERE case_id = ? AND event_id = ?
                    """,
                    (
                        evt.get("event_type", "generic"),
                        evt["title"],
                        evt.get("event_date"),
                        evt.get("valid_from"),
                        evt.get("valid_to"),
                        evt.get("location"),
                        evt.get("description"),
                        _dumps(evt.get("evidence_ids", [])),
                        _dumps(evt.get("metadata", {})),
                        case_id,
                        evt["event_id"],
                    ),
                )
                if commit:
                    self._conn.commit()
                return False
            self._conn.execute(
                """
                INSERT INTO events (
                    case_id, event_id, event_type, title, event_date, valid_from,
                    valid_to, location, description, evidence_ids_json, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    evt["event_id"],
                    evt.get("event_type", "generic"),
                    evt["title"],
                    evt.get("event_date"),
                    evt.get("valid_from"),
                    evt.get("valid_to"),
                    evt.get("location"),
                    evt.get("description"),
                    _dumps(evt.get("evidence_ids", [])),
                    _dumps(evt.get("metadata", {})),
                    utc_now_iso(),
                ),
            )
            if commit:
                self._conn.commit()
            return True

    def list_events(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE case_id = ? ORDER BY created_at ASC",
                (case_id,),
            ).fetchall()
        return [
            {
                "event_id": r["event_id"],
                "event_type": r["event_type"],
                "title": r["title"],
                "event_date": r["event_date"],
                "valid_from": r["valid_from"],
                "valid_to": r["valid_to"],
                "location": r["location"],
                "description": r["description"],
                "evidence_ids": _loads(r["evidence_ids_json"], []),
                "metadata": _loads(r["metadata_json"], {}),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Claims
    # ------------------------------------------------------------------
    def upsert_claim(self, case_id: str, claim: dict[str, Any], *, commit: bool = True) -> bool:
        now = utc_now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM claims WHERE case_id = ? AND claim_id = ?",
                (case_id, claim["claim_id"]),
            ).fetchone()
            params = (
                claim["subject_entity_id"],
                claim["predicate"],
                claim.get("object_entity_id"),
                claim.get("event_id"),
                claim.get("role"),
                claim["claim_status"],
                _dumps(claim["evidence_ids"]),
                claim.get("valid_from"),
                claim.get("valid_to"),
                claim.get("event_date"),
                claim.get("published_at"),
                _dumps(claim.get("independent_source_families", [])),
                _dumps(claim.get("counter_evidence_ids", [])),
                _dumps(claim.get("limitations", [])),
                claim.get("confidence_label"),
                claim.get("numeric_value"),
                claim.get("unit"),
                claim.get("currency"),
                claim.get("direction_note"),
                claim.get("source_claim_type"),
                claim.get("notes"),
            )
            if existing:
                self._conn.execute(
                    """
                    UPDATE claims SET
                        subject_entity_id = ?, predicate = ?, object_entity_id = ?,
                        event_id = ?, role = ?, claim_status = ?, evidence_ids_json = ?,
                        valid_from = ?, valid_to = ?, event_date = ?, published_at = ?,
                        independent_source_families_json = ?, counter_evidence_ids_json = ?,
                        limitations_json = ?, confidence_label = ?,
                        numeric_value = ?, unit = ?, currency = ?, direction_note = ?,
                        source_claim_type = ?, notes = ?, updated_at = ?
                    WHERE case_id = ? AND claim_id = ?
                    """,
                    params + (now, case_id, claim["claim_id"]),
                )
                if commit:
                    self._conn.commit()
                return False
            self._conn.execute(
                """
                INSERT INTO claims (
                    case_id, claim_id, subject_entity_id, predicate, object_entity_id,
                    event_id, role, claim_status, evidence_ids_json, valid_from, valid_to,
                    event_date, published_at, independent_source_families_json,
                    counter_evidence_ids_json, limitations_json, confidence_label,
                    numeric_value, unit, currency, direction_note,
                    source_claim_type, notes,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (case_id, claim["claim_id"]) + params + (now, now),
            )
            if commit:
                self._conn.commit()
            return True

    def get_claim(self, case_id: str, claim_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM claims WHERE case_id = ? AND claim_id = ?",
                (case_id, claim_id),
            ).fetchone()
        return self._row_to_claim(row) if row else None

    def list_claims(
        self, case_id: str, statuses: list[str] | set[str] | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                rows = self._conn.execute(
                    f"SELECT * FROM claims WHERE case_id = ? AND claim_status IN ({placeholders}) ORDER BY created_at ASC",
                    (case_id, *statuses),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM claims WHERE case_id = ? ORDER BY created_at ASC",
                    (case_id,),
                ).fetchall()
        return [self._row_to_claim(r) for r in rows]

    @staticmethod
    def _row_to_claim(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        return {
            "claim_id": row["claim_id"],
            "subject_entity_id": row["subject_entity_id"],
            "predicate": row["predicate"],
            "object_entity_id": row["object_entity_id"],
            "event_id": row["event_id"],
            "role": row["role"],
            "claim_status": row["claim_status"],
            "evidence_ids": _loads(row["evidence_ids_json"], []),
            "valid_from": row["valid_from"],
            "valid_to": row["valid_to"],
            "event_date": row["event_date"],
            "published_at": row["published_at"],
            "independent_source_families": _loads(row["independent_source_families_json"], []),
            "counter_evidence_ids": _loads(row["counter_evidence_ids_json"], []),
            "limitations": _loads(row["limitations_json"], []),
            "confidence_label": row["confidence_label"],
            "numeric_value": row["numeric_value"] if "numeric_value" in keys else None,
            "unit": row["unit"] if "unit" in keys else None,
            "currency": row["currency"] if "currency" in keys else None,
            "direction_note": row["direction_note"] if "direction_note" in keys else None,
            "source_claim_type": row["source_claim_type"] if "source_claim_type" in keys else None,
            "notes": row["notes"] if "notes" in keys else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ------------------------------------------------------------------
    # Candidate Links (strictly separate from claims/Fact Graph)
    # ------------------------------------------------------------------
    def upsert_candidate_link(
        self, case_id: str, link: dict[str, Any], *, commit: bool = True
    ) -> bool:
        now = utc_now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM candidate_links WHERE case_id = ? AND candidate_id = ?",
                (case_id, link["candidate_id"]),
            ).fetchone()
            params = (
                link["source_entity_id"],
                link["target_entity_id"],
                _dumps(link.get("candidate_relation_types", [])),
                _dumps(link.get("algorithm_scores", {})),
                _dumps(link.get("triggering_paths", [])),
                _dumps(link.get("search_questions", [])),
                link.get("status", "pending"),
            )
            if existing:
                self._conn.execute(
                    """
                    UPDATE candidate_links SET
                        source_entity_id = ?, target_entity_id = ?,
                        candidate_relation_types_json = ?, algorithm_scores_json = ?,
                        triggering_paths_json = ?, search_questions_json = ?,
                        status = ?, updated_at = ?
                    WHERE case_id = ? AND candidate_id = ?
                    """,
                    params + (now, case_id, link["candidate_id"]),
                )
                if commit:
                    self._conn.commit()
                return False
            self._conn.execute(
                """
                INSERT INTO candidate_links (
                    case_id, candidate_id, source_entity_id, target_entity_id,
                    candidate_relation_types_json, algorithm_scores_json,
                    triggering_paths_json, search_questions_json, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (case_id, link["candidate_id"]) + params + (now, now),
            )
            if commit:
                self._conn.commit()
            return True

    def list_candidate_links(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM candidate_links WHERE case_id = ? ORDER BY created_at ASC",
                (case_id,),
            ).fetchall()
        return [
            {
                "candidate_id": r["candidate_id"],
                "source_entity_id": r["source_entity_id"],
                "target_entity_id": r["target_entity_id"],
                "candidate_relation_types": _loads(r["candidate_relation_types_json"], []),
                "algorithm_scores": _loads(r["algorithm_scores_json"], {}),
                "triggering_paths": _loads(r["triggering_paths_json"], []),
                "search_questions": _loads(r["search_questions_json"], []),
                "status": r["status"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Verifications
    # ------------------------------------------------------------------
    def save_verification(self, case_id: str, ver: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO verifications (
                    case_id, verification_id, claim_id, recommended_status,
                    independent_source_families_json, supporting_evidence_ids_json,
                    contradicting_evidence_ids_json, can_prove, cannot_prove,
                    details_json, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    ver["verification_id"],
                    ver["claim_id"],
                    ver["recommended_status"],
                    _dumps(ver.get("independent_source_families", [])),
                    _dumps(ver.get("supporting_evidence_ids", [])),
                    _dumps(ver.get("contradicting_evidence_ids", [])),
                    ver["can_prove"],
                    ver["cannot_prove"],
                    _dumps(ver.get("details", {})),
                    ver.get("verified_at") or utc_now_iso(),
                ),
            )
            self._conn.commit()

    def list_verifications(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM verifications WHERE case_id = ? ORDER BY verified_at ASC",
                (case_id,),
            ).fetchall()
        return [
            {
                "verification_id": r["verification_id"],
                "claim_id": r["claim_id"],
                "recommended_status": r["recommended_status"],
                "independent_source_families": _loads(r["independent_source_families_json"], []),
                "supporting_evidence_ids": _loads(r["supporting_evidence_ids_json"], []),
                "contradicting_evidence_ids": _loads(r["contradicting_evidence_ids_json"], []),
                "can_prove": r["can_prove"],
                "cannot_prove": r["cannot_prove"],
                "details": _loads(r["details_json"], {}),
                "verified_at": r["verified_at"],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Analysis runs & snapshots
    # ------------------------------------------------------------------
    def save_analysis_run(self, case_id: str, run: dict[str, Any]) -> None:
        extras = {
            "parameters": run.get("parameters", {}),
            "bridge_candidates": run.get("bridge_candidates", []),
            "co_participation_hints": run.get("co_participation_hints", []),
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO analysis_runs (
                    case_id, analysis_run_id, algorithms_json, projection_json,
                    results_json, reliability, limitations_json, extras_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    run["analysis_run_id"],
                    _dumps(run["algorithms"]),
                    _dumps(run["projection"]),
                    _dumps(run["results"]),
                    run["reliability"],
                    _dumps(run.get("limitations", [])),
                    _dumps(extras),
                    utc_now_iso(),
                ),
            )
            self._conn.commit()

    def list_analysis_runs(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM analysis_runs WHERE case_id = ? ORDER BY created_at ASC",
                (case_id,),
            ).fetchall()
        out = []
        for r in rows:
            extras = _loads(r["extras_json"], {}) if "extras_json" in r.keys() else {}
            out.append(
                {
                    "analysis_run_id": r["analysis_run_id"],
                    "algorithms": _loads(r["algorithms_json"], []),
                    "projection": _loads(r["projection_json"], {}),
                    "results": _loads(r["results_json"], {}),
                    "reliability": r["reliability"],
                    "limitations": _loads(r["limitations_json"], []),
                    "parameters": extras.get("parameters", {}),
                    "bridge_candidates": extras.get("bridge_candidates", []),
                    "co_participation_hints": extras.get("co_participation_hints", []),
                    "created_at": r["created_at"],
                }
            )
        return out

    def save_graph_snapshot(
        self, case_id: str, snapshot_id: str, label: str, round_number: int, snapshot: dict[str, Any]
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO graph_snapshots (
                    case_id, snapshot_id, label, round_number, snapshot_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (case_id, snapshot_id, label, round_number, _dumps(snapshot), utc_now_iso()),
            )
            self._conn.commit()

    def list_graph_snapshots(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM graph_snapshots WHERE case_id = ? ORDER BY created_at ASC",
                (case_id,),
            ).fetchall()
        return [
            {
                "snapshot_id": r["snapshot_id"],
                "label": r["label"],
                "round_number": r["round_number"],
                "snapshot": _loads(r["snapshot_json"], {}),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Gaps & Frontier Tasks
    # ------------------------------------------------------------------
    def replace_open_gaps(self, case_id: str, gaps: list[dict[str, Any]]) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute("DELETE FROM gaps WHERE case_id = ? AND status = 'open'", (case_id,))
            for g in gaps:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO gaps (
                        case_id, gap_id, gap_type, severity, description,
                        target_entity_ids_json, target_event_id, target_claim_id,
                        details_json, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        g["gap_id"],
                        g["gap_type"],
                        float(g["severity"]),
                        g["description"],
                        _dumps(g.get("target_entity_ids", [])),
                        g.get("target_event_id"),
                        g.get("target_claim_id"),
                        _dumps(g.get("details", {})),
                        g.get("status", "open"),
                        now,
                    ),
                )
            self._conn.commit()

    def list_gaps(self, case_id: str, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM gaps WHERE case_id = ? AND status = ? ORDER BY severity DESC",
                    (case_id, status),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM gaps WHERE case_id = ? ORDER BY severity DESC",
                    (case_id,),
                ).fetchall()
        return [
            {
                "gap_id": r["gap_id"],
                "gap_type": r["gap_type"],
                "severity": r["severity"],
                "description": r["description"],
                "target_entity_ids": _loads(r["target_entity_ids_json"], []),
                "target_event_id": r["target_event_id"],
                "target_claim_id": r["target_claim_id"],
                "details": _loads(r["details_json"], {}),
                "status": r["status"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def save_frontier_tasks(self, case_id: str, tasks: list[dict[str, Any]]) -> None:
        now = utc_now_iso()
        with self._lock:
            for t in tasks:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO frontier_tasks (
                        case_id, frontier_task_id, round_id, priority_score,
                        status, task_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        t["frontier_task_id"],
                        t.get("round_id", "ROUND-01"),
                        float(t.get("priority_score", 0.0)),
                        t.get("status", "pending"),
                        _dumps(t),
                        now,
                        now,
                    ),
                )
            self._conn.commit()

    def mark_frontier_task_status(self, case_id: str, frontier_task_id: str, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE frontier_tasks SET status = ?, updated_at = ? WHERE case_id = ? AND frontier_task_id = ?",
                (status, utc_now_iso(), case_id, frontier_task_id),
            )
            self._conn.commit()

    def get_frontier_task(self, case_id: str, frontier_task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM frontier_tasks WHERE case_id = ? AND frontier_task_id = ?",
                (case_id, frontier_task_id),
            ).fetchone()
        if not row:
            return None
        item = _loads(row["task_json"], {})
        item["status"] = row["status"]
        item["priority_score"] = row["priority_score"]
        return item

    def list_frontier_tasks(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM frontier_tasks WHERE case_id = ? ORDER BY priority_score DESC, created_at ASC",
                (case_id,),
            ).fetchall()
        out = []
        for r in rows:
            item = _loads(r["task_json"], {})
            item["status"] = r["status"]
            item["priority_score"] = r["priority_score"]
            out.append(item)
        return out

    # ------------------------------------------------------------------
    # Round metrics, search logs, idempotency, audit
    # ------------------------------------------------------------------
    def add_round_delta(
        self,
        case_id: str,
        round_number: int,
        *,
        new_entities: int = 0,
        new_events: int = 0,
        new_verified_claims: int = 0,
        new_supported_claims: int = 0,
        new_sources: int = 0,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO round_metrics (
                    case_id, round_number, new_entities, new_events,
                    new_verified_claims, new_supported_claims, new_sources, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id, round_number) DO UPDATE SET
                    new_entities = new_entities + excluded.new_entities,
                    new_events = new_events + excluded.new_events,
                    new_verified_claims = new_verified_claims + excluded.new_verified_claims,
                    new_supported_claims = new_supported_claims + excluded.new_supported_claims,
                    new_sources = new_sources + excluded.new_sources,
                    recorded_at = excluded.recorded_at
                """,
                (
                    case_id,
                    round_number,
                    new_entities,
                    new_events,
                    new_verified_claims,
                    new_supported_claims,
                    new_sources,
                    utc_now_iso(),
                ),
            )
            self._conn.commit()

    def list_round_metrics(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM round_metrics WHERE case_id = ? ORDER BY round_number ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def log_search(
        self,
        case_id: str,
        search_id: str,
        round_id: str | None,
        frontier_task_id: str | None,
        source_classes: list[str],
        queries: list[str],
        result_count: int,
        uncovered_classes: list[str],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO search_logs (
                    case_id, search_id, round_id, frontier_task_id,
                    source_classes_json, queries_json, result_count,
                    uncovered_classes_json, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    search_id,
                    round_id,
                    frontier_task_id,
                    _dumps(source_classes),
                    _dumps(queries),
                    result_count,
                    _dumps(uncovered_classes),
                    utc_now_iso(),
                ),
            )
            self._conn.commit()

    def list_search_logs(self, case_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM search_logs WHERE case_id = ? ORDER BY executed_at ASC",
                (case_id,),
            ).fetchall()
        return [
            {
                "search_id": r["search_id"],
                "round_id": r["round_id"],
                "frontier_task_id": r["frontier_task_id"],
                "source_classes": _loads(r["source_classes_json"], []),
                "queries": _loads(r["queries_json"], []),
                "result_count": r["result_count"],
                "uncovered_classes": _loads(r["uncovered_classes_json"], []),
                "executed_at": r["executed_at"],
            }
            for r in rows
        ]

    def get_idempotency(self, case_id: str, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT result_json FROM idempotency_keys WHERE case_id = ? AND idempotency_key = ?",
                (case_id, key),
            ).fetchone()
        return _loads(row["result_json"], None) if row else None

    def save_idempotency(self, case_id: str, key: str, result: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO idempotency_keys (case_id, idempotency_key, result_json, created_at) VALUES (?, ?, ?, ?)",
                (case_id, key, _dumps(result), utc_now_iso()),
            )
            self._conn.commit()

    def commit(self) -> None:
        with self._lock:
            self._conn.commit()

    def append_audit(
        self,
        *,
        activity_id: str,
        case_id: str | None,
        tool_name: str,
        input_hash: str,
        input_summary: str,
        status: str,
        result_id: str | None,
        executed_at: str,
        agent_id: str = "mcp-client",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO audit_log (
                    activity_id, case_id, tool_name, agent_id, input_hash,
                    input_summary, status, result_id, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activity_id,
                    case_id,
                    tool_name,
                    agent_id,
                    input_hash,
                    input_summary[:500],
                    status,
                    result_id,
                    executed_at,
                ),
            )
            self._conn.commit()

    def list_audit(self, case_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_log WHERE case_id = ? ORDER BY executed_at DESC LIMIT ?",
                (case_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]
