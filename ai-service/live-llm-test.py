"""Live LLM test for MicroLens — run this on your own PC.

Why this file exists: calls to Google's Gemini API hang/time out
through this VM's proxy, so a live `llm_used: true` was never achieved
here. On a normal PC the same call should answer in seconds.

Usage (from the microlens-starter folder, Python 3.11+):
    pip install httpx
    set GEMINI_API_KEY=...   (Windows cmd)
    # or: export GEMINI_API_KEY=...   (Mac / Linux)
    python ai-service/live-llm-test.py

It calls the real MicroLens LLM code (`llm_diagnose_with_provider`,
Gemini first, then NVIDIA, then Groq) with the payments-timeout case
(service=payments, span span-pay-1, incident INC-001) and prints the
result. Success looks like:
    provider: gemini
    llm_used: True
    likely_cause: ...
    suggested_fix: ...
    confidence: 0.8
If it prints `llm_used: False`, the key/network failed and MicroLens
would have fallen back to the runbook — check the key and network and
try again.
The key is only read from the environment; it is never written to disk.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

from app.llm import llm_diagnose_with_provider  # noqa: E402

RETRIEVED = [{
    "id": "INC-001",
    "failing_service": "payments",
    "likely_cause": "Payment gateway timed out after 6 seconds",
    "suggested_fix": "Set a 2s timeout, retry once with backoff, check idempotency",
}]

if __name__ == "__main__":
    print("GEMINI_API_KEY set:", bool(os.environ.get("GEMINI_API_KEY")))
    result, provider = llm_diagnose_with_provider(
        service="payments",
        evidence_span_ids=["span-pay-1"],
        error="payments gateway timeout",
        retrieved=RETRIEVED,
    )
    print("provider:", provider)
    print("llm_used:", result is not None)
    if result:
        print("likely_cause:", result["likely_cause"])
        print("suggested_fix:", result["suggested_fix"])
        print("confidence:", result["confidence"])
    else:
        print("No live LLM reply — MicroLens would fall back to the runbook.")
