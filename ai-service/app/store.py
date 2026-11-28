"""Minimal trace store: SQLite failure reports + a JSONL span log.

Why two pieces, and why not a "real" tracing backend:

* The gateway is the only place that knows a request failed *and* which
  service it blames. On failure it POSTs a short report
  (trace_id, failing_service, error) to the AI service's ``/traces``
  endpoint, which lands in SQLite. SQLite survives restarts, needs no
  Docker, no server, no extra dependency (stdlib only).
* The real span IDs live in OpenTelemetry. Each NestJS service writes
  its finished spans to a shared JSONL file via a file span exporter
  (see ``apps/*/src/tracing.ts``) — one JSON object per line, keyed by
  the ``trace_id`` span attribute our gateway generates. The AI service
  reads that file back when it diagnoses a trace it never saw live.

So ``POST /diagnose {"trace_id": ...}`` alone now works: the graph
looks the trace up here first, and only falls back to "caller must
supply the evidence" when the store has nothing for that trace_id.
Nothing here ever invents a span ID — a missing store entry means
"no evidence", and the diagnosis says so (confidence 0.2).

Paths are resolved lazily from the environment so tests can point them
at temp files: ``MICROLENS_TRACE_DB`` (default
``<starter>/data/traces.db``) and ``MICROLENS_SPAN_LOG`` (default
``<starter>/data/spans.jsonl``).
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .traces import normalise_span


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_span_log() -> Path:
    return repo_root() / "data" / "spans.jsonl"


def default_trace_db() -> Path:
    return repo_root() / "data" / "traces.db"


def span_log_path() -> Path:
    return Path(os.environ.get("MICROLENS_SPAN_LOG") or default_span_log())


def trace_db_path() -> Path:
    return Path(os.environ.get("MICROLENS_TRACE_DB") or default_trace_db())


def init_db(path: Path | None = None) -> Path:
    """Create the trace_reports table if it does not exist yet."""
    db = path or trace_db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS trace_reports ("
            "  trace_id TEXT PRIMARY KEY,"
            "  failing_service TEXT,"
            "  error TEXT,"
            "  created_at TEXT NOT NULL"
            ")"
        )
    return db


def save_report(trace_id: str, failing_service: str | None,
                error: str | None, path: Path | None = None) -> None:
    """Store (or replace) the gateway's failure report for a trace."""
    db = init_db(path)
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO trace_reports (trace_id, failing_service, error, created_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(trace_id) DO UPDATE SET"
            "   failing_service=excluded.failing_service,"
            "   error=excluded.error, created_at=excluded.created_at",
            (trace_id, failing_service, error, now),
        )


def get_report(trace_id: str, path: Path | None = None) -> dict | None:
    """Return the stored gateway report for a trace, or None.

    Deliberately does NOT create the database file: a lookup for a
    trace that was never reported must be a cheap miss, not a write.
    """
    db = path or trace_db_path()
    if not db.exists():
        return None
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT trace_id, failing_service, error, created_at"
            " FROM trace_reports WHERE trace_id = ?",
            (trace_id,),
        ).fetchone()
    return dict(row) if row else None


def read_spans(trace_id: str, path: Path | None = None) -> list[dict]:
    """Return the spans recorded in the JSONL span log for a trace.

    Lines are one JSON object each (see ``apps/*/src/tracing.ts``).
    A span_id seen twice keeps its last record. Corrupt lines are
    skipped — a bad line in a log file must not break a diagnosis.
    """
    log = path or span_log_path()
    if not log.exists():
        return []
    by_id: dict[str, dict] = {}
    order: list[str] = []
    with open(log, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                continue
            if raw.get("trace_id") != trace_id:
                continue
            span = normalise_span(raw)
            if not span["service"]:
                continue
            key = span["span_id"] or f"{span['service']}:{span['name']}"
            if key not in by_id:
                order.append(key)
            by_id[key] = span
    return [by_id[k] for k in order]


def lookup_trace(trace_id: str) -> dict | None:
    """Merge the stored report and span log for a trace_id.

    Returns ``{"failing_service", "error", "spans"}``, or None when the
    store knows nothing about this trace at all.
    """
    report = get_report(trace_id)
    spans = read_spans(trace_id)
    if report is None and not spans:
        return None
    return {
        "failing_service": (report or {}).get("failing_service"),
        "error": (report or {}).get("error"),
        "spans": spans,
    }
