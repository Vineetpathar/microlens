"""Trace store: run with the venv python, from microlens-starter/.

    python ai-service/test_store.py

Checks, all against temp files (never the real data/ store):
(1) a gateway report survives a "restart" (new connection reads it
back), (2) spans written to the JSONL log are read back for the right
trace_id only, corrupt lines are skipped, (3) POST /diagnose
{"trace_id": ...} alone — no failing_service, no spans — diagnoses
from the store and cites the real span IDs, (4) an unknown trace_id
still says "no service" instead of guessing, (5) caller-supplied
evidence always wins over the store.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="microlens-test-store-")
os.environ["MICROLENS_TRACE_DB"] = os.path.join(_tmp, "traces.db")
os.environ["MICROLENS_SPAN_LOG"] = os.path.join(_tmp, "spans.jsonl")
for _key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY", "DATABASE_URL"):
    os.environ.pop(_key, None)

# Tests must not pick up a real key from a developer's .env file.
os.environ["MICROLENS_NO_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient

from app import store
from app.main import app

client = TestClient(app)


def main():
    trace_id = "store-test-trace-1"

    # 1. Report survives a restart (fresh connection reads it back).
    store.save_report(trace_id, "payments", "payments failed")
    assert store.get_report(trace_id)["failing_service"] == "payments"
    assert store.get_report("no-such-trace") is None
    print("OK gateway report stored and read back; unknown trace -> None")

    # 2. Span log: right trace only, corrupt lines skipped.
    log = Path(os.environ["MICROLENS_SPAN_LOG"])
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w", encoding="utf-8") as f:
        f.write("this is not json\n")
        f.write(json.dumps({
            "trace_id": "some-other-trace", "span_id": "span-xxx",
            "service": "payments", "name": "payments.charge",
            "status": "error", "duration_ms": 100, "error": "boom"}) + "\n")
        f.write(json.dumps({
            "trace_id": trace_id, "span_id": "span-pay-9",
            "service": "payments", "name": "payments.charge",
            "status": "error", "duration_ms": 6000,
            "error": "gateway timeout"}) + "\n")
    spans = store.read_spans(trace_id)
    assert [s["span_id"] for s in spans] == ["span-pay-9"], spans
    print("OK span log read back for the right trace; corrupt line skipped")

    # 3. Diagnose by trace_id alone: service + real span IDs from store.
    res = client.post("/diagnose", json={"trace_id": trace_id})
    assert res.status_code == 200, res.text
    d = res.json()
    assert d["failing_service"] == "payments", d
    assert d["evidence_span_ids"] == ["span-pay-9"], d
    assert d["confidence"] == 0.9, d
    assert d["evidence_source"] == "trace-store", d
    assert d["llm_used"] is False, d
    print("OK POST /diagnose {trace_id} alone cites the stored span at 0.9")

    # 3b. The /traces endpoints expose what the store knows.
    res = client.get(f"/traces/{trace_id}")
    assert res.status_code == 200, res.text
    assert res.json()["spans"][0]["span_id"] == "span-pay-9"
    assert client.get("/traces/no-such-trace").status_code == 404
    print("OK GET /traces/{trace_id} returns the stored trace; unknown -> 404")

    # 4. Unknown trace_id: no guessing.
    d = client.post("/diagnose", json={"trace_id": "never-seen"}).json()
    assert d["failing_service"] is None and d["confidence"] == 0.2, d
    print("OK unknown trace_id -> no service, confidence 0.2")

    # 5. Caller-supplied evidence wins over the store.
    d = client.post("/diagnose", json={
        "trace_id": trace_id, "failing_service": "inventory",
        "error": "inventory stale",
        "spans": [{"span_id": "span-inv-9", "service": "inventory",
                   "name": "inventory.reserve", "status": "error",
                   "error": "stale:true stock -1"}],
    }).json()
    assert d["failing_service"] == "inventory", d
    assert d["evidence_span_ids"] == ["span-inv-9"], d
    assert d["evidence_source"] == "spans", d
    print("OK caller-supplied evidence wins over the store")

    print("All trace store tests passed.")


if __name__ == "__main__":
    main()
