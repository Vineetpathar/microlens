"""MicroLens Week 2: LangGraph diagnosis graph.

Four nodes, each a small function -- the part interviewers ask about:

    collect -> correlate -> retrieve -> diagnose

The diagnose node is deterministic by default: it grounds the
diagnosis in the retrieved past incident (cause + fix quoted from the
runbook) instead of free-text generation. That is the anti-hallucination
story from the build plan -- structured output, cited span IDs, retrieval
before diagnosis -- and it means the service runs with no LLM API key.

With a free LLM key set, the diagnose node calls the first available
provider in the chain Gemini -> NVIDIA NIM -> Groq (see ``app/llm.py``)
to write the cause + fix for the already-correlated service, constrained
to the same structured JSON; the service and the evidence span IDs still
come from correlation, never from the model. Any LLM failure falls back
to the runbook path.
"""

from __future__ import annotations

import re
from typing import TypedDict

from langgraph.graph import END, StateGraph

from . import retrieval, store
from .llm import llm_diagnose_with_provider
from .traces import collect_trace


class DiagnosisState(TypedDict, total=False):
    trace_id: str
    failing_service: str | None
    error: str | None
    spans: list[dict]
    trace: dict
    correlated_service: str | None
    evidence_span_ids: list[str]
    retrieved: list[dict]
    retrieval_source: str
    diagnosis: dict


def collect(state: DiagnosisState) -> DiagnosisState:
    state["trace"] = collect_trace(
        trace_id=state["trace_id"],
        failing_service=state.get("failing_service"),
        error=state.get("error"),
        spans=state.get("spans") or [],
    )
    # Trace-store lookup: if the caller gave no spans (or no failing
    # service), try the store by trace_id alone. The store merges the
    # gateway's failure report (SQLite) with the spans the services
    # wrote to the JSONL span log. Caller-supplied evidence always wins;
    # the store only fills gaps, and never invents span IDs.
    trace = state["trace"]
    if not trace["spans"] or not trace["failing_service_reported"]:
        stored = store.lookup_trace(state["trace_id"])
        if stored is not None:
            spans_from_store = False
            if not trace["spans"] and stored["spans"]:
                trace["spans"] = stored["spans"]
                spans_from_store = True
            if (not trace["failing_service_reported"]
                    and stored.get("failing_service")):
                trace["failing_service_reported"] = stored["failing_service"]
                trace["error"] = trace["error"] or stored.get("error")
            if spans_from_store:
                trace["evidence_source"] = "trace-store"
            elif trace["evidence_source"] == "gateway-report":
                trace["evidence_source"] = "trace-store-report"
    return state


def correlate(state: DiagnosisState) -> DiagnosisState:
    """Name the failing service from the evidence.

    Preference order, so one service's error span cannot hijack a
    diagnosis the gateway already blamed on another service:
    1. error spans from the service the gateway reported;
    2. the first error span's service;
    3. the gateway report alone (no spans cited);
    4. nothing — the diagnosis says so instead of guessing.
    Evidence is only the error spans of the correlated service.
    """
    trace = state["trace"]
    error_spans = [s for s in trace["spans"] if s["status"] == "error"]
    reported = trace["failing_service_reported"]
    if error_spans:
        if reported and any(s["service"] == reported for s in error_spans):
            service = reported
        else:
            service = error_spans[0]["service"]
        state["correlated_service"] = service
        state["evidence_span_ids"] = [
            s["span_id"] for s in error_spans
            if s["service"] == service and s["span_id"]
        ]
    elif reported:
        state["correlated_service"] = reported
        state["evidence_span_ids"] = []
    else:
        state["correlated_service"] = None
        state["evidence_span_ids"] = []
    return state


def retrieve(state: DiagnosisState) -> DiagnosisState:
    trace = state["trace"]
    # No evidence to retrieve against (no service, no error, no spans):
    # return nothing instead of the top-3 incidents by default. An
    # unknown trace_id must not come back citing unrelated runbooks.
    if (not state.get("correlated_service") and not trace.get("error")
            and not trace.get("spans")):
        state["retrieved"] = []
        state["retrieval_source"] = "none"
        return state
    query_parts = [
        state.get("correlated_service") or "",
        trace.get("error") or "",
        " ".join(s["name"] for s in trace["spans"]),
        # Span error text is the most discriminating evidence (e.g.
        # "gateway timeout" separates INC-001 from INC-005, both payments).
        " ".join(str(s.get("error") or "") for s in trace["spans"]),
    ]
    state["retrieved"], state["retrieval_source"] = retrieval.retrieve_with_source(
        " ".join(query_parts), top_k=3,
    )
    return state


def diagnose(state: DiagnosisState) -> DiagnosisState:
    """Structured diagnosis grounded in the retrieved incident.

    With a free LLM key set (Gemini, then NVIDIA NIM, then Groq — see
    ``app/llm.py``), the LLM writes the cause + fix for the
    already-correlated service; the failing service and evidence span
    IDs always come from correlation, never from the model. Without a
    key -- or if every call fails or returns bad JSON -- the cause and
    fix come from the retrieved runbook instead, exactly as before
    (``llm_used: False``).
    """
    service = state.get("correlated_service")
    retrieved = state.get("retrieved") or []
    evidence = state.get("evidence_span_ids") or []
    retrieval_source = state.get("retrieval_source") or "keyword"
    match = next(
        (r for r in retrieved if r["failing_service"] == service), None
    ) if service else None

    llm_used = False
    llm_provider = None
    if service:
        try:
            llm, llm_provider = llm_diagnose_with_provider(
                service=service,
                evidence_span_ids=evidence,
                error=state["trace"].get("error"),
                retrieved=retrieved,
            )
        except Exception:
            llm, llm_provider = None, None  # LLM step must never break the diagnosis.
        if llm is not None:
            state["diagnosis"] = {
                "trace_id": state["trace_id"],
                "failing_service": service,
                "evidence_span_ids": evidence,
                "likely_cause": llm["likely_cause"],
                "suggested_fix": llm["suggested_fix"],
                "confidence": llm["confidence"],
                "retrieved_incident_ids": [r["id"] for r in retrieved],
                "llm_used": True,
                "llm_provider": llm_provider,
                "retrieval_source": retrieval_source,
                "evidence_source": state["trace"]["evidence_source"],
            }
            return state

    if match:
        likely_cause = match["likely_cause"]
        suggested_fix = match["suggested_fix"]
        # Calibration fix (found by the unseen-failure eval): a runbook
        # match is only strong when the incident's keywords share a
        # token with the *error text* (the error field + span error
        # texts), beyond the service name. A payments 429 is not a
        # payments timeout just because both are payments — quoting
        # the timeout runbook at 0.9 would be confidently wrong.
        # Generic span-name tokens ("reserve", "charge") do NOT count:
        # they appear in almost every incident for a service. A weak
        # match still cites the closest runbook, but at 0.6 and with a
        # warning, so the reader knows to verify it. Only meaningful
        # for keyword retrieval, which reports incident keywords; the
        # pgvector path keeps 0.9/0.75.
        strong = True
        if retrieval_source == "keyword":
            error_text = (state["trace"].get("error") or "") + " " + " ".join(
                str(s.get("error") or "") for s in state["trace"]["spans"]
            )
            error_tokens = set(re.findall(r"[a-z0-9]+", error_text.lower()))
            kw_tokens = set()
            for kw in match.get("keywords") or []:
                kw_tokens.update(re.findall(r"[a-z0-9]+", str(kw).lower()))
            kw_tokens.discard((service or "").lower())
            strong = bool(error_tokens & kw_tokens)
        if evidence and not strong:
            confidence = 0.6
            likely_cause = (
                likely_cause
                + f" [Closest runbook for {service}; this exact failure"
                " mode is not in the seed data — verify before acting.]"
            )
        else:
            confidence = 0.9 if evidence else 0.75
        retrieved_ids = [match["id"]]
    elif service:
        likely_cause = (
            f"{service} failed, but no past incident in the seed data "
            "matches this failure closely enough to cite a cause."
        )
        suggested_fix = (
            f"Check the {service} span and logs for this trace_id, "
            "then add the incident to seed/incidents.json so the next "
            "diagnosis can cite it."
        )
        confidence = 0.4
        retrieved_ids = [r["id"] for r in retrieved]
    else:
        likely_cause = "No failing service could be identified from the evidence supplied."
        suggested_fix = (
            "Re-run with spans from the trace, or with the gateway's "
            "failingService from its 502 response."
        )
        confidence = 0.2
        # No service could be identified, so there is nothing to cite:
        # an unknown trace must not come back quoting INC-001/002/003.
        retrieved_ids = []

    state["diagnosis"] = {
        "trace_id": state["trace_id"],
        "failing_service": service,
        "evidence_span_ids": evidence,
        "likely_cause": likely_cause,
        "suggested_fix": suggested_fix,
        "confidence": confidence,
        "retrieved_incident_ids": retrieved_ids,
        "llm_used": llm_used,
        "llm_provider": llm_provider,
        "retrieval_source": retrieval_source,
        "evidence_source": state["trace"]["evidence_source"],
    }
    return state


def build_graph():
    graph = StateGraph(DiagnosisState)
    graph.add_node("collect", collect)
    graph.add_node("correlate", correlate)
    graph.add_node("retrieve", retrieve)
    graph.add_node("diagnose", diagnose)
    graph.set_entry_point("collect")
    graph.add_edge("collect", "correlate")
    graph.add_edge("correlate", "retrieve")
    graph.add_edge("retrieve", "diagnose")
    graph.add_edge("diagnose", END)
    return graph.compile()


APP_GRAPH = build_graph()


def diagnose_trace(trace_id: str, failing_service: str | None = None,
                   error: str | None = None,
                   spans: list[dict] | None = None) -> dict:
    result = APP_GRAPH.invoke({
        "trace_id": trace_id,
        "failing_service": failing_service,
        "error": error,
        "spans": spans or [],
    })
    return result["diagnosis"]
