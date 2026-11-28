"""MicroLens LLM step (Gemini) for the ``diagnose`` node.

The graph's deterministic runbook path stays the default: with no
``GEMINI_API_KEY`` in the environment, :func:`llm_diagnose` returns
``None`` immediately -- no network call, no key needed, and the service
behaves exactly as before (``llm_used: False``).

With a key set, the LLM writes the cause + fix for the *already
correlated* failing service, prompted with the evidence span IDs and
the retrieved past incidents, and constrained to return the same
structured JSON. Two guardrails keep the anti-hallucination story:

* the LLM never names the failing service -- the graph keeps the
  correlated service and the real evidence span IDs, whatever the
  model returns;
* any failure (no key, network error, bad JSON, empty fields) returns
  ``None`` and the caller falls back to the runbook diagnosis.

Get a free key at Google AI Studio (https://aistudio.google.com) --
the user already has Google AI Pro, so this is the obvious first
provider, but no key is stored anywhere in this repo: copy
``.env.example`` to ``.env`` and set the key there (the AI service
loads ``.env`` on startup, see ``app/dotenv.py``), or export it per
shell (``export GEMINI_API_KEY=...``) — exported variables win.
"""

from __future__ import annotations

import json
import os

import httpx

MODEL = "gemini-3.8-flash"
ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL}:generateContent"
)
TIMEOUT_SECS = 20.0


def _prompt(*, service: str, evidence_span_ids: list[str],
            error: str | None, retrieved: list[dict]) -> str:
    incidents = "\n".join(
        f"- {r.get('id')}: service={r.get('failing_service')}, "
        f"cause={r.get('likely_cause')}, fix={r.get('suggested_fix')}"
        for r in retrieved
    ) or "(no past incident retrieved)"
    return (
        "You diagnose a failed request in a microservices system. "
        "A trace has already identified the failing service; do NOT "
        "name a different service and do NOT invent span IDs, services "
        "or incidents.\n\n"
        f"Failing service: {service}\n"
        f"Evidence span IDs: {', '.join(evidence_span_ids) or '(none)'}\n"
        f"Error text: {error or '(none)'}\n"
        "Retrieved past incidents (most similar first):\n"
        f"{incidents}\n\n"
        "Write a short likely_cause and a concrete suggested_fix, "
        "grounded in the retrieved incident above when one matches, "
        "or in the error text when none matches. Reply with JSON only, "
        "exactly these keys: "
        '{"likely_cause": "...", "suggested_fix": "...", '
        '"confidence": 0.0-1.0}. '
        "Confidence must reflect the evidence: at most 0.9 with span "
        "evidence, at most 0.75 without it."
    )


def _validate(raw: object) -> dict | None:
    """Accept only a well-formed diagnosis dict; clamp confidence."""
    if not isinstance(raw, dict):
        return None
    cause = raw.get("likely_cause")
    fix = raw.get("suggested_fix")
    confidence = raw.get("confidence")
    if not isinstance(cause, str) or not cause.strip():
        return None
    if not isinstance(fix, str) or not fix.strip():
        return None
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        return None
    return {
        "likely_cause": cause.strip(),
        "suggested_fix": fix.strip(),
        "confidence": max(0.2, min(0.9, float(confidence))),
    }


def llm_diagnose(*, service: str, evidence_span_ids: list[str],
                 error: str | None, retrieved: list[dict],
                 api_key: str | None = None,
                 transport: httpx.BaseTransport | None = None) -> dict | None:
    """Call Gemini for a diagnosis, or ``None`` to fall back to runbook.

    ``api_key`` defaults to the ``GEMINI_API_KEY`` environment variable.
    ``transport`` exists only so tests can inject a mocked response
    without network access.
    """
    key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY")
    if not key:
        return None
    try:
        payload = {
            "contents": [{"parts": [{"text": _prompt(
                service=service,
                evidence_span_ids=evidence_span_ids,
                error=error,
                retrieved=retrieved,
            )}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.2,
            },
        }
        with httpx.Client(transport=transport,
                          timeout=TIMEOUT_SECS) as client:
            res = client.post(ENDPOINT, params={"key": key}, json=payload)
            res.raise_for_status()
            text = res.json()["candidates"][0]["content"]["parts"][0]["text"]
        return _validate(json.loads(text))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Free fallbacks: NVIDIA NIM and Groq (OpenAI-compatible chat completions)
#
# Both offer free tiers with no credit card at signup (checked
# 2026-11-21; limits and model lists rotate, so check the provider page
# before relying on one): NVIDIA NIM via the NVIDIA Developer Program,
# key from build.nvidia.com; Groq via console.groq.com. Both speak the
# OpenAI chat-completions format, so one small caller covers both.
# The chain in :func:`llm_diagnose_with_provider` tries Gemini first,
# then NVIDIA, then Groq, then gives up and the graph uses the runbook.
# Same guardrails as Gemini: the model never names the failing service
# and never invents span IDs — the graph keeps the correlated service
# and the real evidence span IDs whatever the model returns.
# ---------------------------------------------------------------------------

OPENAI_COMPATIBLE_PROVIDERS = {
    "nvidia": {
        "base_url": "https://integrate.api.nvidia.com/v1",
        "model": "nvidia/llama-3.1-nemotron-70b-instruct",
        "env_var": "NVIDIA_API_KEY",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
        "env_var": "GROQ_API_KEY",
    },
}


def _extract_json_text(text: str) -> str:
    """Strip markdown fences (```json ... ```) if a model adds them."""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    return text


def _openai_chat_completion(*, provider: str, service: str,
                            evidence_span_ids: list[str],
                            error: str | None, retrieved: list[dict],
                            api_key: str | None = None,
                            transport: httpx.BaseTransport | None = None,
                            ) -> dict | None:
    """One OpenAI-compatible chat-completions call, or None on any failure."""
    cfg = OPENAI_COMPATIBLE_PROVIDERS[provider]
    key = api_key if api_key is not None else os.environ.get(cfg["env_var"])
    if not key:
        return None
    body = {
        "model": cfg["model"],
        "messages": [
            {"role": "system",
             "content": "You diagnose failed requests in a microservices"
                        " system. Reply with JSON only."},
            {"role": "user", "content": _prompt(
                service=service,
                evidence_span_ids=evidence_span_ids,
                error=error,
                retrieved=retrieved,
            )},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    try:
        with httpx.Client(transport=transport,
                          timeout=TIMEOUT_SECS) as client:
            url = f"{cfg['base_url']}/chat/completions"
            headers = {"Authorization": f"Bearer {key}"}
            res = client.post(url, headers=headers, json=body)
            if res.status_code == 400:
                # Some NIM/Groq models reject response_format: retry
                # once without it and parse the text ourselves.
                body.pop("response_format")
                res = client.post(url, headers=headers, json=body)
            res.raise_for_status()
            text = res.json()["choices"][0]["message"]["content"]
        return _validate(json.loads(_extract_json_text(text)))
    except Exception:
        return None


def llm_diagnose_openai(*, provider: str, service: str,
                        evidence_span_ids: list[str],
                        error: str | None, retrieved: list[dict],
                        api_key: str | None = None,
                        transport: httpx.BaseTransport | None = None,
                        ) -> dict | None:
    """Call one OpenAI-compatible provider (``"nvidia"`` / ``"groq"``)."""
    if provider not in OPENAI_COMPATIBLE_PROVIDERS:
        raise ValueError(f"unknown provider: {provider}")
    return _openai_chat_completion(
        provider=provider, service=service,
        evidence_span_ids=evidence_span_ids, error=error,
        retrieved=retrieved, api_key=api_key, transport=transport,
    )


def llm_diagnose_with_provider(*, service: str, evidence_span_ids: list[str],
                               error: str | None, retrieved: list[dict],
                               transports: dict | None = None,
                               ) -> tuple[dict | None, str | None]:
    """Try each configured free LLM in turn; return (diagnosis, provider).

    Order: Gemini, then NVIDIA NIM, then Groq. ``transports`` maps a
    provider name to an ``httpx.BaseTransport`` — tests only; production
    passes nothing and each call uses the real network. Returns
    ``(None, None)`` when no key is set anywhere or every call fails,
    and the caller falls back to the runbook diagnosis.
    """
    transports = transports or {}
    gemini = llm_diagnose(
        service=service, evidence_span_ids=evidence_span_ids,
        error=error, retrieved=retrieved,
        transport=transports.get("gemini"),
    )
    if gemini is not None:
        return gemini, "gemini"
    for provider in ("nvidia", "groq"):
        result = llm_diagnose_openai(
            provider=provider, service=service,
            evidence_span_ids=evidence_span_ids, error=error,
            retrieved=retrieved, transport=transports.get(provider),
        )
        if result is not None:
            return result, provider
    return None, None
