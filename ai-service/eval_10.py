"""Week 3 honest eval: 10 failure cases through POST /diagnose.

Run with the venv python, from microlens-starter/:

    python ai-service/eval_10.py

Scoring is deliberately strict and reported as measured, not claimed:
  - service_ok:   failing_service == expected service
  - incident_ok:  expected incident id is the FIRST retrieved incident
                  (diagnose() only grounds its cause/fix in that first match)
  - evidence_ok:  the cited span ids are exactly the error spans supplied
                  (no span id invented; an all-healthy trace correctly
                  cites none, even though spans were supplied)

Cases 1-3 are the three Week 1 injectable failures (with spans).
Cases 4-10 are the other seven seeded incidents (INC-004..INC-010),
written from their symptoms in seed/incidents.json — the service can
only diagnose these from the evidence in the payload, because there is
still no trace store and no LLM call (llm_used is False throughout).
"""

import json
import os
import sys
import tempfile
from pathlib import Path

# Tests must never touch the network, a real key, or the real trace
# store — even if the shell they run in happens to have keys set.
for _key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY", "DATABASE_URL"):
    os.environ.pop(_key, None)
_tmp = tempfile.mkdtemp(prefix="microlens-test-eval10-")
os.environ["MICROLENS_TRACE_DB"] = os.path.join(_tmp, "traces.db")
os.environ["MICROLENS_SPAN_LOG"] = os.path.join(_tmp, "spans.jsonl")

# Tests must not pick up a real key from a developer's .env file.
os.environ["MICROLENS_NO_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

CASES = [
    # (name, payload, expected service, expected incident)
    ("payments-timeout (INC-001, spans)",
     {"trace_id": "eval-01", "failing_service": "payments",
      "error": "payments failed",
      "spans": [{"span_id": "span-pay-1", "service": "payments",
                 "name": "payments.charge", "status": "error",
                 "duration_ms": 6000, "error": "gateway timeout"}]},
     "payments", "INC-001"),
    ("inventory-stale (INC-002, spans)",
     {"trace_id": "eval-02", "failing_service": "inventory",
      "error": "inventory stale",
      "spans": [{"span_id": "span-inv-1", "service": "inventory",
                 "name": "inventory.reserve", "status": "error",
                 "error": "stale:true stock -1"}]},
     "inventory", "INC-002"),
    ("orders-db-slow (INC-003, spans)",
     {"trace_id": "eval-03", "failing_service": "orders",
      "error": "orders db slow",
      "spans": [{"span_id": "span-ord-1", "service": "orders",
                 "name": "orders.create", "status": "error",
                 "duration_ms": 3000, "error": "db timeout"}]},
     "orders", "INC-003"),
    ("gateway 502, no downstream error (INC-004, spans all ok)",
     {"trace_id": "eval-04", "failing_service": "gateway",
      "error": "gateway abort timeout",
      "spans": [
          {"span_id": "span-gw-1", "service": "gateway",
           "name": "gateway.create-order", "status": "ok", "duration_ms": 8000},
          {"span_id": "span-pay-2", "service": "payments",
           "name": "payments.charge", "status": "ok", "duration_ms": 120},
          {"span_id": "span-inv-2", "service": "inventory",
           "name": "inventory.reserve", "status": "ok", "duration_ms": 90}]},
     "gateway", "INC-004"),
    ("payments double charge (INC-005, spans)",
     {"trace_id": "eval-05", "failing_service": "payments",
      "error": "payments double charge",
      "spans": [
          {"span_id": "span-pay-3", "service": "payments",
           "name": "payments.charge", "status": "error",
           "error": "double charge retry idempotency"},
          {"span_id": "span-pay-4", "service": "payments",
           "name": "payments.charge", "status": "error",
           "error": "double charge retry idempotency"}]},
     "payments", "INC-005"),
    ("inventory reservation lost after restart (INC-006, spans)",
     {"trace_id": "eval-06", "failing_service": "inventory",
      "error": "inventory reservation lost",
      "spans": [{"span_id": "span-inv-3", "service": "inventory",
                 "name": "inventory.reserve", "status": "error",
                 "error": "reservation lost after restart in-memory"}]},
     "inventory", "INC-006"),
    ("order succeeds, payment never attempted (INC-007, gateway report)",
     {"trace_id": "eval-07", "failing_service": "gateway",
      "error": "gateway missing payment swallowed error",
      "spans": [{"span_id": "span-gw-2", "service": "gateway",
                 "name": "gateway.create-order", "status": "ok",
                 "error": "missing payment swallowed error"}]},
     "gateway", "INC-007"),
    ("trace ids differ across services (INC-008, gateway report)",
     {"trace_id": "eval-08", "failing_service": "gateway",
      "error": "traceId correlation header not forwarded",
      "spans": [{"span_id": "span-gw-3", "service": "gateway",
                 "name": "gateway.create-order", "status": "ok",
                 "error": "traceId correlation header"}]},
     "gateway", "INC-008"),
    ("payments slow at peak, pool exhausted (INC-009, spans)",
     {"trace_id": "eval-09", "failing_service": "payments",
      "error": "payments slow peak connection pool",
      "spans": [{"span_id": "span-pay-5", "service": "payments",
                 "name": "payments.charge", "status": "error",
                 "duration_ms": 9000, "error": "connection pool exhausted peak slow"}]},
     "payments", "INC-009"),
    ("inventory race, negative stock (INC-010, spans)",
     {"trace_id": "eval-10", "failing_service": "inventory",
      "error": "inventory race condition negative stock",
      "spans": [{"span_id": "span-inv-4", "service": "inventory",
                 "name": "inventory.reserve", "status": "error",
                 "error": "race condition negative stock concurrent"}]},
     "inventory", "INC-010"),
]


def main():
    rows = []
    for name, payload, exp_service, exp_incident in CASES:
        res = client.post("/diagnose", json=payload)
        assert res.status_code == 200, res.text
        d = res.json()
        retrieved = d["retrieved_incident_ids"]
        service_ok = d["failing_service"] == exp_service
        incident_ok = bool(retrieved) and retrieved[0] == exp_incident
        expected_evidence = [
            s["span_id"] for s in payload.get("spans", [])
            if s.get("status") == "error" and s.get("span_id")
        ]
        evidence_ok = d["evidence_span_ids"] == expected_evidence
        passed = service_ok and incident_ok and evidence_ok
        rows.append({
            "case": name, "expected_service": exp_service,
            "expected_incident": exp_incident,
            "got_service": d["failing_service"],
            "retrieved_incident_ids": retrieved,
            "evidence_span_ids": d["evidence_span_ids"],
            "confidence": d["confidence"], "llm_used": d["llm_used"],
            "service_ok": service_ok, "incident_ok": incident_ok,
            "evidence_ok": evidence_ok, "passed": passed,
        })
        mark = "PASS" if passed else "FAIL"
        print(f"{mark} {name}: service={d['failing_service']} "
              f"(want {exp_service}), retrieved={retrieved} "
              f"(want first {exp_incident}), spans={d['evidence_span_ids']}, "
              f"conf={d['confidence']}")

    summary = {
        "total": len(rows),
        "service_correct": sum(r["service_ok"] for r in rows),
        "incident_first_correct": sum(r["incident_ok"] for r in rows),
        "evidence_correct": sum(r["evidence_ok"] for r in rows),
        "fully_passed": sum(r["passed"] for r in rows),
        "llm_used_any": any(r["llm_used"] for r in rows),
        "rows": rows,
    }
    out = Path(__file__).resolve().parent / "eval_10_results.json"
    out.write_text(json.dumps(summary, indent=2))
    print(f"\n{summary['fully_passed']}/{summary['total']} fully passed "
          f"(service {summary['service_correct']}/{summary['total']}, "
          f"first incident {summary['incident_first_correct']}/{summary['total']}, "
          f"evidence {summary['evidence_correct']}/{summary['total']})")
    print(f"Results written to {out}")


if __name__ == "__main__":
    main()
