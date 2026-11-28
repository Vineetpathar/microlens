"""Retrieve step: find the most similar past incidents for a failing trace.

This is keyword retrieval over ``seed/incidents.json`` -- the same 10
incidents + runbooks the Week 1 starter ships. It is deliberately a single
function, ``retrieve(query_text, top_k=3)``, so the pgvector lookup from the
build plan can replace it later without touching the LangGraph nodes:
same input (a query string), same output (ranked incidents with scores).

Scoring is token overlap between the query and each incident's title,
symptoms and keywords, with a bonus when the incident's failing service
matches the service named in the query. No embeddings, no database, no
network -- it runs anywhere the starter runs.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

# Once a pgvector attempt has failed in this process (no Postgres,
# no driver, wrong DSN), stop trying on every request: a failed
# connect costs up to the 3s timeout each time, and the keyword path
# is the correct answer while the database is down. The flag is
# process-local and resets on restart.
_PGVECTOR_UNAVAILABLE = False

SEED_PATH = Path(__file__).resolve().parents[2] / "seed" / "incidents.json"

_STOPWORDS = {
    "the", "a", "an", "and", "or", "on", "in", "of", "to", "with", "after",
    "then", "from", "for", "is", "are", "was", "but", "when", "that",
}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if w not in _STOPWORDS and len(w) > 1}


def load_incidents() -> list[dict]:
    with open(SEED_PATH, encoding="utf-8") as f:
        return json.load(f)


def retrieve(query_text: str, top_k: int = 3) -> list[dict]:
    """Return the top_k incidents ranked by keyword overlap with the query."""
    query_tokens = _tokens(query_text or "")
    ranked: list[tuple[float, dict]] = []
    for incident in load_incidents():
        haystack = " ".join([
            incident.get("title", ""),
            incident.get("symptoms", ""),
            " ".join(incident.get("keywords", [])),
        ])
        overlap = query_tokens & _tokens(haystack)
        score = len(overlap)
        # Bonus when the incident is about the same service that failed.
        if incident.get("failing_service") and incident["failing_service"] in query_tokens:
            score += 2
        ranked.append((float(score), {
            "id": incident.get("id"),
            "title": incident.get("title"),
            "failing_service": incident.get("failing_service"),
            "likely_cause": incident.get("likely_cause"),
            "suggested_fix": incident.get("suggested_fix"),
            "keywords": incident.get("keywords", []),
            "score": float(score),
            "matched_keywords": sorted(overlap),
        }))
    ranked.sort(key=lambda item: (-item[0], item[1]["id"] or ""))
    return [item for _, item in ranked[:top_k]]


def retrieve_with_source(query_text: str, top_k: int = 3) -> tuple[list[dict], str]:
    """Retrieve incidents, preferring pgvector when Postgres is up.

    Returns ``(incidents, source)`` where source is ``"pgvector"`` or
    ``"keyword"``. pgvector is attempted only when ``DATABASE_URL`` is
    set; any failure (no driver, no server, bad DSN) falls back to
    keyword retrieval, and the failure is remembered for the rest of
    the process so a down database never slows down every diagnosis.
    """
    global _PGVECTOR_UNAVAILABLE
    if os.environ.get("DATABASE_URL") and not _PGVECTOR_UNAVAILABLE:
        try:
            from .pgvector_retrieval import retrieve_pgvector

            return retrieve_pgvector(query_text, top_k=top_k), "pgvector"
        except Exception:
            _PGVECTOR_UNAVAILABLE = True
    return retrieve(query_text, top_k=top_k), "keyword"
