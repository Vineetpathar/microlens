"""LLM diagnose step: run with the venv python, from microlens-starter/.

    python ai-service/test_llm.py

No API key and no network needed: every provider is simulated with
httpx.MockTransport. Checks (1) no key -> None (runbook fallback),
(2) a well-formed mocked Gemini reply is used, (3) garbage /
wrong-shape replies fall back to None, (4) the graph wiring keeps
the correlated service and real span IDs even when the model is
mocked, (5) an LLM failure in the graph falls back to the runbook,
(6) the fallback chain: Gemini fails -> NVIDIA NIM is used,
(7) NVIDIA fails -> Groq is used, (8) no keys anywhere -> (None, None),
(9) a provider that rejects response_format is retried once without
it, and fenced ```json replies are parsed.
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
_tmp = tempfile.mkdtemp(prefix="microlens-test-llm-")
os.environ["MICROLENS_TRACE_DB"] = os.path.join(_tmp, "traces.db")
os.environ["MICROLENS_SPAN_LOG"] = os.path.join(_tmp, "spans.jsonl")

# Tests must not pick up a real key from a developer's .env file.
os.environ["MICROLENS_NO_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx

from app import graph
from app.llm import (
    _validate,
    llm_diagnose,
    llm_diagnose_openai,
    llm_diagnose_with_provider,
)


def gemini_response(text: str) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def openai_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


def mock_transport(payload: dict, status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "generateContent" in str(request.url), request.url
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler)


def openai_mock_transport(payload: dict, status: int = 200,
                          expect_host: str | None = None,
                          ) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "chat/completions" in str(request.url), request.url
        if expect_host:
            assert expect_host in str(request.url), request.url
        assert request.headers.get("Authorization", "").startswith("Bearer "), request.headers
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler)


RETRIEVED = [{
    "id": "INC-001", "failing_service": "payments",
    "likely_cause": "Payments gateway timed out after 6s.",
    "suggested_fix": "Retry with backoff; check the payments gateway.",
}]

GOOD_JSON = json.dumps({
    "likely_cause": "Payments gateway timed out under load.",
    "suggested_fix": "Retry with exponential backoff and alert on-call.",
    "confidence": 0.99,
})


def main():
    # 1. No key -> no call, fall back.
    assert llm_diagnose(service="payments", evidence_span_ids=["span-pay-1"],
                        error="gateway timeout", retrieved=RETRIEVED,
                        api_key=None) is None
    print("OK no key -> None (runbook fallback)")

    # 2. Well-formed mocked reply is used; confidence clamped to <= 0.9.
    good = mock_transport(gemini_response(GOOD_JSON))
    d = llm_diagnose(service="payments", evidence_span_ids=["span-pay-1"],
                     error="gateway timeout", retrieved=RETRIEVED,
                     api_key="test-key", transport=good)
    assert d is not None and d["confidence"] == 0.9, d
    assert "gateway timed out" in d["likely_cause"], d
    print("OK mocked Gemini reply used, confidence clamped to 0.9")

    # 3. Garbage / wrong-shape replies fall back to None.
    for bad_text in ["not json at all",
                     json.dumps({"likely_cause": "", "suggested_fix": "x",
                                 "confidence": 0.5}),
                     json.dumps({"likely_cause": "x", "suggested_fix": "y"})]:
        bad = mock_transport(gemini_response(bad_text))
        assert llm_diagnose(service="payments", evidence_span_ids=[],
                            error=None, retrieved=[],
                            api_key="test-key", transport=bad) is None, bad_text
    assert _validate({"likely_cause": "x", "suggested_fix": "y",
                      "confidence": "high"}) is None
    print("OK bad JSON / empty fields / non-numeric confidence -> None")

    # 4. Graph wiring: mocked LLM writes cause+fix, but the service and
    # evidence span IDs still come from correlation, not the model.
    real_chain = graph.llm_diagnose_with_provider
    graph.llm_diagnose_with_provider = lambda **kw: ({
        "likely_cause": "LLM-written cause.",
        "suggested_fix": "LLM-written fix.",
        "confidence": 0.85,
    }, "gemini")
    try:
        d = graph.diagnose_trace(
            "trace-pay-1", failing_service="payments",
            error="payments failed",
            spans=[{"span_id": "span-pay-1", "service": "payments",
                    "name": "payments.charge", "status": "error",
                    "duration_ms": 6000, "error": "gateway timeout"}])
        assert d["llm_used"] is True, d
        assert d["llm_provider"] == "gemini", d
        assert d["failing_service"] == "payments", d
        assert d["evidence_span_ids"] == ["span-pay-1"], d
        assert d["likely_cause"] == "LLM-written cause.", d
        print("OK graph wiring: llm_used=True, provider recorded, service/spans from evidence")
    finally:
        graph.llm_diagnose_with_provider = real_chain

    # 5. LLM failure in the graph -> runbook fallback, llm_used False.
    graph.llm_diagnose_with_provider = lambda **kw: (_ for _ in ()).throw(
        RuntimeError("boom"))
    try:
        d = graph.diagnose_trace(
            "trace-pay-1", failing_service="payments",
            error="payments failed",
            spans=[{"span_id": "span-pay-1", "service": "payments",
                    "name": "payments.charge", "status": "error",
                    "duration_ms": 6000, "error": "gateway timeout"}])
        assert d["llm_used"] is False, d
        assert d["failing_service"] == "payments", d
        assert "INC-001" in d["retrieved_incident_ids"], d
        print("OK LLM exception -> runbook fallback, llm_used=False")
    finally:
        graph.llm_diagnose_with_provider = real_chain

    # 6. Chain: Gemini has no key, NVIDIA has a key -> NVIDIA is used.
    os.environ["NVIDIA_API_KEY"] = "test-nvidia-key"
    try:
        nvidia = openai_mock_transport(
            openai_response(GOOD_JSON),
            expect_host="integrate.api.nvidia.com")
        d, provider = llm_diagnose_with_provider(
            service="payments", evidence_span_ids=["span-pay-1"],
            error="gateway timeout", retrieved=RETRIEVED,
            transports={"nvidia": nvidia})
        assert provider == "nvidia" and d is not None, (provider, d)
        assert d["confidence"] == 0.9, d
        print("OK fallback chain: no Gemini key -> NVIDIA NIM used")
    finally:
        os.environ.pop("NVIDIA_API_KEY", None)

    # 7. Chain: Gemini + NVIDIA both fail -> Groq is used.
    os.environ["GEMINI_API_KEY"] = "test-gemini-key"
    os.environ["NVIDIA_API_KEY"] = "test-nvidia-key"
    os.environ["GROQ_API_KEY"] = "test-groq-key"
    try:
        bad_gemini = mock_transport(gemini_response("not json"), status=200)
        bad_nvidia = openai_mock_transport(
            openai_response("not json"),
            expect_host="integrate.api.nvidia.com")
        good_groq = openai_mock_transport(
            openai_response(GOOD_JSON), expect_host="api.groq.com")
        d, provider = llm_diagnose_with_provider(
            service="payments", evidence_span_ids=["span-pay-1"],
            error="gateway timeout", retrieved=RETRIEVED,
            transports={"gemini": bad_gemini, "nvidia": bad_nvidia,
                        "groq": good_groq})
        assert provider == "groq" and d is not None, (provider, d)
        print("OK fallback chain: Gemini + NVIDIA fail -> Groq used")
    finally:
        for _key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY"):
            os.environ.pop(_key, None)

    # 8. No keys anywhere -> (None, None), no network attempted.
    d, provider = llm_diagnose_with_provider(
        service="payments", evidence_span_ids=["span-pay-1"],
        error="gateway timeout", retrieved=RETRIEVED)
    assert (d, provider) == (None, None), (d, provider)
    print("OK fallback chain: no keys -> (None, None)")

    # 9. Provider rejects response_format (400) -> retried once without
    # it; a fenced ```json reply is parsed.
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            assert "response_format" in request.content.decode(), "first call must ask for JSON"
            return httpx.Response(400, json={"error": "bad request"})
        return httpx.Response(200, json=openai_response(
            "```json\n" + GOOD_JSON + "\n```"))

    os.environ["GROQ_API_KEY"] = "test-groq-key"
    try:
        d = llm_diagnose_openai(
            provider="groq", service="payments",
            evidence_span_ids=["span-pay-1"], error="gateway timeout",
            retrieved=RETRIEVED, transport=httpx.MockTransport(flaky))
        assert d is not None and d["confidence"] == 0.9, d
        assert calls["n"] == 2, calls
        print("OK 400 on response_format -> retried without it; fenced JSON parsed")
    finally:
        os.environ.pop("GROQ_API_KEY", None)

    print("All LLM diagnose tests passed.")


if __name__ == "__main__":
    main()
