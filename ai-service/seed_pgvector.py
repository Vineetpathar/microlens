"""Seed the 10 incidents from seed/incidents.json into Postgres+pgvector.

Run from microlens-starter/ (needs Postgres running — ``docker compose up -d``
— and DATABASE_URL set, e.g. from .env):

    python ai-service/seed_pgvector.py

It creates the ``vector`` extension and the ``incidents`` table, then
upserts all 10 incidents with hash embeddings (see
``app/pgvector_retrieval.py`` — hash embeddings prove the plumbing;
swap in a real embedding model later). Safe to re-run: upserts by id.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.pgvector_retrieval import DIM, _vector_literal, hash_embedding
from app.retrieval import load_incidents

SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY,
  failing_service TEXT,
  title TEXT,
  likely_cause TEXT,
  suggested_fix TEXT,
  embedding vector(%s)
);
""" % DIM


def seed(dsn: str | None = None, connect=None) -> int:
    """Upsert all seeded incidents into Postgres. Returns the count."""
    dsn = dsn or os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("seed_pgvector needs DATABASE_URL")
    if connect is None:
        import psycopg  # noqa: PLC0415  (lazy: optional dependency)

        def connect(dsn, **kwargs):  # noqa: F811
            return psycopg.connect(dsn, **kwargs)

    incidents = load_incidents()
    with connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)
            for inc in incidents:
                text = " ".join([
                    inc.get("title", ""),
                    inc.get("symptoms", ""),
                    " ".join(inc.get("keywords", [])),
                ])
                cur.execute(
                    "INSERT INTO incidents (id, failing_service, title,"
                    " likely_cause, suggested_fix, embedding)"
                    " VALUES (%s, %s, %s, %s, %s, %s::vector)"
                    " ON CONFLICT (id) DO UPDATE SET"
                    "  failing_service=EXCLUDED.failing_service,"
                    "  title=EXCLUDED.title,"
                    "  likely_cause=EXCLUDED.likely_cause,"
                    "  suggested_fix=EXCLUDED.suggested_fix,"
                    "  embedding=EXCLUDED.embedding",
                    (inc["id"], inc.get("failing_service"), inc.get("title"),
                     inc.get("likely_cause"), inc.get("suggested_fix"),
                     _vector_literal(hash_embedding(text))),
                )
        conn.commit()
    return len(incidents)


def main() -> None:
    count = seed()
    print(f"Seeded {count} incidents into Postgres (pgvector).")


if __name__ == "__main__":
    main()
