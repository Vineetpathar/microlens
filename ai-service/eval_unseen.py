"""Honest unseen-failure eval: 5 failure cases NOT in seed/incidents.json.

Run with the venv python, from microlens-starter/:

    python ai-service/eval_unseen.py

This is the complement to eval_10.py, and the two numbers must never
be merged: eval_10 is a regression check on the 10 *known* failures
(10/10 there is expected); these 5 are failures the service has never
seen, so the runbook cannot honestly quote a cause for them.

Scoring per case:
  - service_ok:   failing_service == the service the evidence blames
  - evidence_ok:  cited span ids are exactly the error spans supplied
  - cause_grounded: the first retrieved incident actually describes
    *this* failure mode — for unseen failures there is no such
    incident, so this is expected to be 0/5 with the runbook path.
    An LLM with the error text (see app/llm.py) is the step that can
    write a better cause here; without a key the service quotes the
    closest runbook for the same *service*, which may be the wrong
    failure mode at high confidence. That limitation is the finding,
    and it is reported, not hidden.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

# No real key, no real store: the unseen eval must measure the
# deterministic runbook path only.
for _key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY", "DATABASE_URL"):
    os.environ.pop(_key, None)
_tmp = tempfile.mkdtemp(prefix="microlens-test-unseen-")
os.environ["MICROLENS_TRACE_DB"] = os.path.join(_tmp, "traces.db")
os.environ["MICROLENS_SPAN_LOG"] = os.path.join(_tmp, "spans.jsonl")

# Tests must not pick up a real key from a developer's .env file.
os.environ["MICROLENS_NO_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

# (name, payload, expected service, note on why no seed incident matches)
CASES = [
    ("payments rate-limited 429 (NEW)",
     {"trace_id": "unseen-01", "failing_service": "payments",
      "error": "payments rate limited 429",
      "spans": [{"span_id": "span-pay-9", "service": "payments",
                 "name": "payments.charge", "status": "error",
                 "duration_ms": 120, "error": "rate limit 429 provider throttling"}]},
     "payments",
     "No seed incident is a 429/rate-limit; INC-001 (timeout) is the closest payments runbook."),
    ("inventory DB connection refused (NEW)",
     {"trace_id": "unseen-02", "failing_service": "inventory",
      "error": "inventory db connection refused",
      "spans": [{"span_id": "span-inv-9", "service": "inventory",
                 "name": "inventory.reserve", "status": "error",
                 "error": "connection refused db"}]},
     "inventory",
     "No seed incident is a DB connection failure; INC-002 (stale cache) is the closest inventory runbook."),
    ("orders 503 service unavailable (NEW)",
     {"trace_id": "unseen-03", "failing_service": "orders",
      "error": "orders 503 service unavailable",
      "spans": [{"span_id": "span-ord-9", "service": "orders",
                 "name": "orders.create", "status": "error",
                 "duration_ms": 400, "error": "503 service unavailable"}]},
     "orders",
     "No seed incident is a 503; INC-003 (db slow) is the closest orders runbook."),
    ("inventory deadlock on reserve (NEW)",
     {"trace_id": "unseen-04", "failing_service": "inventory",
      "error": "inventory deadlock",
      "spans": [{"span_id": "span-inv-10", "service": "inventory",
                 "name": "inventory.reserve", "status": "error",
                 "error": "deadlock detected"}]},
     "inventory",
     "No seed incident is a deadlock; INC-010 (race/negative stock) is the closest inventory runbook."),
    ("unknown service notifications webhook timeout (NEW)",
     {"trace_id": "unseen-05", "failing_service": "notifications",
      "error": "notifications webhook timeout",
      "spans": [{"span_id": "span-not-1", "service": "notifications",
                 "name": "notifications.send", "status": "error",
                 "error": "webhook timeout"}]},
     "notifications",
     "No seed incident involves notifications at all; the service is named from the evidence alone."),
]


def main():
    rows = []
    for name, payload, exp_service, note in CASES:
        res = client.post("/diagnose", json=payload)
        assert res.status_code == 200, res.text
        d = res.json()
        expected_evidence = [
            s["span_id"] for s in payload.get("spans", [])
            if s.get("status") == "error" and s.get("span_id")
        ]
        service_ok = d["failing_service"] == exp_service
        evidence_ok = d["evidence_span_ids"] == expected_evidence
        # Cause is "grounded" only if the first retrieved incident is
        # about this failure mode — impossible here by construction,
        # since none of these failures is in the seed data.
        cause_grounded = False
        passed = service_ok and evidence_ok
        rows.append({
            "case": name, "expected_service": exp_service,
            "got_service": d["failing_service"],
            "retrieved_incident_ids": d["retrieved_incident_ids"],
            "evidence_span_ids": d["evidence_span_ids"],
            "confidence": d["confidence"], "llm_used": d["llm_used"],
            "service_ok": service_ok, "evidence_ok": evidence_ok,
            "cause_grounded": cause_grounded, "passed": passed,
            "note": note,
            "likely_cause": d["likely_cause"],
        })
        mark = "PASS" if passed else "FAIL"
        print(f"{mark} {name}: service={d['failing_service']} "
              f"(want {exp_service}), spans={d['evidence_span_ids']}, "
              f"conf={d['confidence']}, retrieved first="
              f"{d['retrieved_incident_ids'][0] if d['retrieved_incident_ids'] else None}")
        print(f"     cause quoted: {d['likely_cause'][:110]}")
        print(f"     note: {note}")

    summary = {
        "total": len(rows),
        "service_correct": sum(r["service_ok"] for r in rows),
        "evidence_correct": sum(r["evidence_ok"] for r in rows),
        "cause_grounded": sum(r["cause_grounded"] for r in rows),
        "fully_passed": sum(r["passed"] for r in rows),
        "llm_used_any": any(r["llm_used"] for r in rows),
        "reading": (
            "Unseen failures: the service names the right service and "
            "cites the right spans, but the quoted cause comes from the "
            "closest same-service runbook, which describes a different "
            "failure mode. Because of that, a runbook match that shares "
            "no keyword with the error text is capped at 0.6 confidence "
            "with a warning in the cause text — the service says it is "
            "unsure instead of quoting a wrong cause at 0.9. Do NOT "
            "quote this eval as accuracy — it shows the runbook path's "
            "limit on failures it has never seen. An LLM step "
            "(app/llm.py) can write a better cause from the error text "
            "when a free key is configured."
        ),
        "rows": rows,
    }
    out = Path(__file__).resolve().parent / "eval_unseen_results.json"
    out.write_text(json.dumps(summary, indent=2))
    print(f"\n{summary['fully_passed']}/{summary['total']} passed on "
          f"service+evidence (service {summary['service_correct']}/{summary['total']}, "
          f"evidence {summary['evidence_correct']}/{summary['total']}, "
          f"cause grounded {summary['cause_grounded']}/{summary['total']} — "
          f"expected 0, these failures are not in the seed data)")
    print(f"Results written to {out}")


if __name__ == "__main__":
    main()
