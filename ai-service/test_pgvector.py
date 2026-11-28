"""pgvector retrieval: run with the venv python, from microlens-starter/.

    python ai-service/test_pgvector.py

No live Postgres needed: the pgvector path is exercised with a fake
connection object, and the fallback path is exercised by pointing
DATABASE_URL at a dead host. Checks (1) no DATABASE_URL -> keyword
retrieval, (2) DATABASE_URL set but unreachable -> keyword retrieval
(and the failure is remembered, so the second call does not retry),
(3) a fake pgvector connection returns ranked incidents with
source="pgvector", (4) the seed script issues the extension + table +
10 upserts against a fake connection, (5) hash embeddings are
deterministic and unit-norm.
"""

import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="microlens-test-pgvector-")
os.environ["MICROLENS_TRACE_DB"] = os.path.join(_tmp, "traces.db")
os.environ["MICROLENS_SPAN_LOG"] = os.path.join(_tmp, "spans.jsonl")
for _key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(_key, None)
os.environ.pop("DATABASE_URL", None)

# Tests must not pick up a real key from a developer's .env file.
os.environ["MICROLENS_NO_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import retrieval
from app.pgvector_retrieval import hash_embedding, retrieve_pgvector
from seed_pgvector import seed


class FakeCursor:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append((sql, params))

    def fetchall(self):
        return self.rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def main():
    # 1. No DATABASE_URL -> keyword retrieval.
    results, source = retrieval.retrieve_with_source("payments timeout", top_k=3)
    assert source == "keyword", source
    assert results[0]["id"] == "INC-001", results
    print("OK no DATABASE_URL -> keyword retrieval, INC-001 first")

    # 2. DATABASE_URL set but unreachable -> keyword fallback, remembered.
    retrieval._PGVECTOR_UNAVAILABLE = False
    os.environ["DATABASE_URL"] = "postgresql://microlens:microlens@localhost:59999/microlens"
    try:
        results, source = retrieval.retrieve_with_source("payments timeout", top_k=3)
        assert source == "keyword", source
        assert retrieval._PGVECTOR_UNAVAILABLE is True
        # Second call must not retry the dead database.
        results, source = retrieval.retrieve_with_source("payments timeout", top_k=3)
        assert source == "keyword", source
        print("OK unreachable Postgres -> keyword fallback, failure remembered")
    finally:
        os.environ.pop("DATABASE_URL", None)
        retrieval._PGVECTOR_UNAVAILABLE = False

    # 3. Fake pgvector connection -> ranked incidents, source="pgvector".
    rows = [
        ("INC-001", "payments", "Payments gateway timeout on checkout",
         "payments provider latency", "Add a 2s timeout + one retry", 0.12),
        ("INC-005", "payments", "Payments charged twice on retry",
         "gateway retried without idempotency key", "Send an idempotency key", 0.31),
    ]
    cursor = FakeCursor(rows=rows)

    def fake_connect(dsn, **kwargs):
        assert "connect_timeout" in kwargs, kwargs
        return FakeConnection(cursor)

    out = retrieve_pgvector("payments timeout", top_k=2,
                            dsn="postgresql://fake/db", connect=fake_connect)
    assert [r["id"] for r in out] == ["INC-001", "INC-005"], out
    assert out[0]["score"] > out[1]["score"], out  # closer distance = higher score
    assert "embedding <=>" in cursor.statements[0][0], cursor.statements
    print("OK fake pgvector connection -> ranked incidents, closer first")

    # 4. Seed script issues extension + table + 10 upserts.
    seed_cursor = FakeCursor()
    count = seed(dsn="postgresql://fake/db",
                 connect=lambda dsn, **kw: FakeConnection(seed_cursor))
    assert count == 10, count
    joined = " ".join(sql for sql, _ in seed_cursor.statements)
    assert "CREATE EXTENSION IF NOT EXISTS vector" in joined
    assert "CREATE TABLE IF NOT EXISTS incidents" in joined
    inserts = [s for s, _ in seed_cursor.statements if "INSERT INTO incidents" in s]
    assert len(inserts) == 10, len(inserts)
    print("OK seed script: extension + table + 10 upserts")

    # 5. Hash embeddings are deterministic and unit-norm.
    a = hash_embedding("payments gateway timeout")
    b = hash_embedding("payments gateway timeout")
    assert a == b and len(a) == 128
    assert abs(sum(v * v for v in a) - 1.0) < 1e-6
    assert hash_embedding("inventory stale") != a
    print("OK hash embeddings deterministic, 128-dim, unit-norm")

    print("All pgvector tests passed.")


if __name__ == "__main__":
    main()
