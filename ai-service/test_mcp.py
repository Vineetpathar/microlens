"""MCP server test: run with the venv python, from microlens-starter/.

    python ai-service/test_mcp.py

No network, no live LLM call, no real key: the diagnose tool is
exercised through the MCP server's own in-memory call path
(``mcp.list_tools`` / ``mcp.call_tool``), with the trace store
pointed at a temp dir, exactly like the other AI-service tests.
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

# Tests must never touch the network, a real key, or the real trace
# store — even if the shell they run in happens to have keys set.
for _key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY", "DATABASE_URL"):
    os.environ.pop(_key, None)
_tmp = tempfile.mkdtemp(prefix="microlens-test-mcp-")
os.environ["MICROLENS_TRACE_DB"] = os.path.join(_tmp, "traces.db")
os.environ["MICROLENS_SPAN_LOG"] = os.path.join(_tmp, "spans.jsonl")

# Tests must not pick up a real key from a developer's .env file.
os.environ["MICROLENS_NO_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.mcp_server import mcp  # noqa: E402


def _payload(result):
    """Unpack an MCP CallToolResult into the plain dict/list the tool returned."""
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        # MCP v2 wraps a list return as {"result": [...]}.
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    text = "".join(
        getattr(part, "text", "") for part in (result.content or [])
    )
    return json.loads(text)


async def main():
    tools = await mcp.list_tools()
    names = sorted(t.name for t in tools)
    assert names == ["diagnose_trace", "get_trace", "list_incidents"], names
    print(f"OK tools/list: {names}")

    # Payments timeout, with span evidence — the same case as
    # test_diagnose.py, now reached through the MCP tool.
    result = await mcp.call_tool("diagnose_trace", {
        "trace_id": "trace-pay-1",
        "failing_service": "payments",
        "error": "payments failed",
        "spans": [{"span_id": "span-pay-1", "service": "payments",
                   "name": "payments.charge", "status": "error",
                   "duration_ms": 6000, "error": "gateway timeout"}],
    })
    assert not result.is_error, result
    d = _payload(result)
    assert d["failing_service"] == "payments", d
    assert "INC-001" in d["retrieved_incident_ids"], d
    assert d["evidence_span_ids"] == ["span-pay-1"], d
    assert d["confidence"] == 0.9, d
    assert d["llm_used"] is False, d
    print("OK diagnose_trace: payments -> INC-001 (confidence 0.9, "
          f"spans {d['evidence_span_ids']}, llm_used False)")

    # Unknown trace: a 404-style error object, not an exception.
    result = await mcp.call_tool("get_trace", {"trace_id": "trace-nope-1"})
    assert not result.is_error, result
    g = _payload(result)
    assert g == {"error": "no trace stored", "trace_id": "trace-nope-1"}, g
    print("OK get_trace: unknown id -> {'error': 'no trace stored'}")

    # Seeded incidents.
    result = await mcp.call_tool("list_incidents", {})
    assert not result.is_error, result
    incidents = _payload(result)
    assert len(incidents) == 10, incidents
    assert [i["id"] for i in incidents] == [f"INC-{n:03d}" for n in range(1, 11)], incidents
    assert all(
        set(i) == {"id", "failing_service", "likely_cause", "suggested_fix"}
        for i in incidents
    ), incidents
    print("OK list_incidents: 10 incidents (INC-001..INC-010)")

    print("All MCP tests passed.")


if __name__ == "__main__":
    asyncio.run(main())
