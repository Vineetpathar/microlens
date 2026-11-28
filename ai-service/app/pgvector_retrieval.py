"""pgvector retrieval (optional): same interface as keyword retrieval.

Embeddings here are deterministic *hash* embeddings: each token is
hashed into one of 128 buckets and the vector is unit-normalised.
No model, no network, no API key. That is deliberate, and it is the
honest limit of this path: it proves the pgvector plumbing works
(schema, seeding, vector query, ranking) without pretending the
vectors carry real semantic meaning. Swap :func:`hash_embedding` for
a real embedding model (Gemini embeddings, Voyage, …) later — the
query and the seed script do not change, only the embedding function.

If Postgres is unreachable or ``psycopg`` is not installed, the
import/connect raises and the caller (``retrieval.retrieve_with_source``)
falls back to keyword retrieval. Nothing in the default test run needs
a database.
"""

from __future__ import annotations

import hashlib
import math
import os
import re

DIM = 128


def hash_embedding(text: str, dim: int = DIM) -> list[float]:
    """Deterministic unit-norm vector: token -> hashed bucket."""
    vec = [0.0] * dim
    for token in re.findall(r"[a-z0-9]+", (text or "").lower()):
        bucket = int(hashlib.sha256(token.encode()).hexdigest(), 16) % dim
        vec[bucket] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


def retrieve_pgvector(query_text: str, top_k: int = 3,
                      dsn: str | None = None,
                      connect=None) -> list[dict]:
    """Rank seeded incidents by pgvector cosine distance.

    ``connect`` is injectable so tests can pass a fake connection
    instead of a live database. In production it defaults to
    ``psycopg.connect`` (imported lazily — the module must import
    fine when psycopg is absent).
    """
    dsn = dsn or os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("pgvector retrieval needs DATABASE_URL")
    if connect is None:
        import psycopg  # noqa: PLC0415  (lazy: optional dependency)

        def connect(dsn, **kwargs):  # noqa: F811
            return psycopg.connect(dsn, **kwargs)

    emb = _vector_literal(hash_embedding(query_text))
    with connect(dsn, connect_timeout=3) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, failing_service, title, likely_cause,"
                " suggested_fix, embedding <=> %s::vector AS distance"
                " FROM incidents ORDER BY distance LIMIT %s",
                (emb, top_k),
            )
            rows = cur.fetchall()
    out = []
    for row in rows:
        incident_id, service, title, cause, fix, distance = row
        out.append({
            "id": incident_id,
            "title": title,
            "failing_service": service,
            "likely_cause": cause,
            "suggested_fix": fix,
            # Same "higher is better" convention as keyword retrieval.
            "score": round(1.0 - float(distance), 4),
            "keywords": [],
            "matched_keywords": [],
        })
    return out
