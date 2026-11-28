"""Week 2 checkpoint test: run with the venv python, from microlens-starter/.

    python ai-service/test_diagnose.py

Checks the three Week 1 failure modes each diagnose correctly, plus the
no-evidence case, which must say so instead of guessing.
"""

import os
import sys
import tempfile
from pathlib import Path

# Tests must never touch the network, a real key, or the real trace
# store — even if the shell they run in happens to have keys set.
for _key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY", "DATABASE_URL"):
    os.environ.pop(_key, None)
_tmp = tempfile.mkdtemp(prefix="microlens-test-diagnose-")
os.environ["MICROLENS_TRACE_DB"] = os.path.join(_tmp, "traces.db")
os.environ["MICROLENS_SPAN_LOG"] = os.path.join(_tmp, "spans.jsonl")

# Tests must not pick up a real key from a developer's .env file.
os.environ["MICROLENS_NO_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def diagnose(payload):
    res = client.post("/diagnose", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def main():
    cases = [
        # (payload, expected service, expected incident)
        ({
            "trace_id": "trace-pay-1", "failing_service": "payments",
            "error": "payments failed",
            "spans": [{"span_id": "span-pay-1", "service": "payments",
                       "name": "payments.charge", "status": "error",
                       "duration_ms": 6000, "error": "gateway timeout"}],
        }, "payments", "INC-001"),
        ({
            "trace_id": "trace-inv-1", "failing_service": "inventory",
            "error": "inventory stale",
            "spans": [{"span_id": "span-inv-1", "service": "inventory",
                       "name": "inventory.reserve", "status": "error",
                       "error": "stale:true stock -1"}],
        }, "inventory", "INC-002"),
        ({
            "trace_id": "trace-ord-1", "failing_service": "orders",
            "error": "orders db slow",
            "spans": [{"span_id": "span-ord-1", "service": "orders",
                       "name": "orders.create", "status": "error",
                       "duration_ms": 3000, "error": "db timeout"}],
        }, "orders", "INC-003"),
        # Gateway report only, no spans: must name the service, cite no
        # span IDs, and cap confidence below the span-evidence case.
        ({
            "trace_id": "trace-pay-2", "failing_service": "payments",
            "error": "payments failed",
        }, "payments", "INC-001"),
    ]
    for payload, service, incident in cases:
        d = diagnose(payload)
        assert d["failing_service"] == service, d
        assert incident in d["retrieved_incident_ids"], d
        assert d["llm_used"] is False, d
        print(f"OK {payload['trace_id']}: {service} -> {incident} "
              f"(confidence {d['confidence']}, spans {d['evidence_span_ids']})")
        if payload.get("spans"):
            assert d["evidence_span_ids"], d
            assert d["confidence"] == 0.9, d
        else:
            assert d["evidence_span_ids"] == [], d
            assert d["confidence"] == 0.75, d

    # No evidence at all: must not invent a failing service, and the
    # evidence source must say "none" — not "gateway-report", which
    # would claim a report that was never supplied.
    d = diagnose({"trace_id": "trace-none-1"})
    assert d["failing_service"] is None and d["confidence"] == 0.2, d
    assert d["evidence_source"] == "none", d
    # Unknown trace must not cite unrelated incidents.
    assert d["retrieved_incident_ids"] == [], d
    assert d["retrieval_source"] == "none", d
    print("OK trace-none-1: no service named, confidence 0.2, evidence_source none, retrieved_incident_ids []")

    print("All Week 2 checkpoint tests passed.")


if __name__ == "__main__":
    main()
