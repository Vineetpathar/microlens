# MicroLens — AI service (FastAPI + LangGraph)

Diagnoses a failed order from its trace. `POST /diagnose` with
either a full evidence payload or just a `trace_id`; it returns a
structured diagnosis naming the failing service, the evidence span
IDs, the likely cause, a suggested fix, and a confidence.

## Run it

```bash
# From microlens-starter/:
python3 -m venv .venv-ai && .venv-ai/bin/pip install -r ai-service/requirements.txt
.venv-ai/bin/uvicorn app.main:app --app-dir ai-service --port 8000
# -> http://localhost:8000  (GET /health)
```

No key, no database, no Docker needed: the service runs on keyword
retrieval + the runbook path with `llm_used: false`.

## Endpoints

- `GET /health` — `{"status": "ok", "service": "microlens-ai", "version": "0.4.0"}`
- `POST /diagnose` — the graph. Body: `trace_id` plus optional
  `failing_service`, `error`, `spans[]` (`span_id`, `service`,
  `name`, `status`, `error`), `error_summary`. Returns
  `failing_service`, `evidence_span_ids`, `likely_cause`,
  `suggested_fix`, `confidence`, `retrieved_incident_ids`,
  `llm_used`, `llm_provider`, `retrieval_source`
  (`keyword` | `pgvector`), `evidence_source`
  (`spans` | `trace-store` | `trace-store-report` |
  `gateway-report` | `none`).
- `POST /traces` — ingest a gateway failure report
  (`trace_id`, `failing_service`, optional `error`). Best-effort.
- `GET /traces/{trace_id}` — the stored report for a trace
  (404 when unknown). The demo page uses this to show the timeline.

## MCP server (`app/mcp_server.py`)

The same diagnosis graph is also exposed as an MCP server
(`mcp` Python SDK v2, stdio transport, server name `microlens`),
so an MCP client can call it directly. The tools are thin wrappers
over the code the HTTP service already uses — no duplicated
diagnosis logic.

```bash
# From ai-service/ (the client spawns it over stdio):
python -m app.mcp_server
```

Example client config (Claude Desktop, `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "microlens": {
      "command": "/path/to/microlens-starter/ai-service/.venv-ai/bin/python",
      "args": ["-m", "app.mcp_server"],
      "cwd": "/path/to/microlens-starter/ai-service"
    }
  }
}
```

Tools:

- `diagnose_trace(trace_id, failing_service?, error?, spans?)` —
  calls the LangGraph diagnosis and returns its diagnosis JSON
  (`failing_service`, `evidence_span_ids`, `likely_cause`,
  `suggested_fix`, `confidence`, `retrieved_incident_ids`,
  `llm_used`, `llm_provider`).
- `get_trace(trace_id)` — what the trace store knows about a
  trace; returns `{"error": "no trace stored"}` when unknown.
- `list_incidents()` — the 10 seeded past incidents (`id`,
  `failing_service`, `likely_cause`, `suggested_fix`).

Verified with `python ai-service/test_mcp.py` (in-memory
client/server calls, no network) and a real stdio smoke test
against a live MCP client session. No key is needed; with no key
the diagnosis comes from the runbook with `llm_used: false`.

## How it works — collect → correlate → retrieve → diagnose

- **collect**: evidence supplied by the caller wins; if the caller
  sent only a `trace_id`, the trace store is looked up for the
  gateway's report and the span log (`data/spans.jsonl`).
- **correlate**: the failing service comes from the error spans
  (preferring the service the gateway blamed), else the gateway
  report alone, else nothing (confidence 0.2, no service).
  Evidence is only the error spans of the correlated service.
- **retrieve**: pgvector when Postgres is up, else keyword retrieval
  over `seed/incidents.json` (10 incidents + runbooks).
- **diagnose**: structured JSON only. The LLM never names the
  failing service and never invents span IDs — correlation already
  did that, and the LLM only writes cause + fix for the correlated
  service. Any LLM failure falls back to the runbook diagnosis
  (`llm_used: false`).

### The trace store (`app/store.py`)

Two files under `ai-service/data/` (gitignored), both stdlib-only
and both surviving a restart:

- `traces.db` (SQLite) — `trace_reports`: `trace_id`, `service`,
  `error`, `reported_at`.
- `spans.jsonl` — one JSON object per finished span, written by the
  NestJS apps' file exporter, keyed by `traceId`/`spanId`; corrupt
  lines are skipped, duplicate span IDs are deduped.

Env overrides: `MICROLENS_TRACE_DB`, `MICROLENS_SPAN_LOG`. The
gateway reports failures to `POST /traces` (`AI_SERVICE_URL`,
default `http://localhost:8000`, 1s timeout, all errors swallowed)
and each NestJS service writes its spans to the shared span log.

### The LLM chain (`app/llm.py`)

With no key: `llm_used: false`, cause + fix from the retrieved
runbook. With a free key exported in your shell, `diagnose` tries
in order — Gemini (`GEMINI_API_KEY`, `gemini-3.8-flash` via Google
AI Studio), NVIDIA NIM (`NVIDIA_API_KEY`,
`nvidia/llama-3.1-nemotron-70b-instruct` at
`integrate.api.nvidia.com/v1`), Groq (`GROQ_API_KEY`,
`llama-3.3-70b-versatile` at `api.groq.com/openai/v1`). The
OpenAI-compatible calls ask for `response_format: {"type":
"json_object"}` and retry once without it on a 400; fenced
```json blocks are stripped. The model's confidence is clamped to
0.9. No key is stored anywhere in this repo; copy `.env.example`
to `.env` and set a key there (loaded on startup by
`app/dotenv.py`, exported variables win), or export a key per
shell. Tests are mocked — **no live LLM call has been made yet**.

### Retrieval (`app/retrieval.py`, `app/pgvector_retrieval.py`)

Default is keyword retrieval: token-overlap scoring against each
incident's title + symptoms + keywords. With `DATABASE_URL` set
and Postgres+pgvector reachable, it uses pgvector instead
(`retrieval_source: "pgvector"`); any failure falls back to keyword
and is remembered for the rest of the process, so a down database
never costs a connect timeout on every diagnosis. Seed with
`python ai-service/seed_pgvector.py` (needs `docker compose up -d`
from `microlens-starter/`).

Honest limit: the pgvector embeddings are deterministic *hash*
embeddings (128-dim, token-hashed, unit-norm) — no model, no API
key. They prove the plumbing (schema, seeding, vector query);
they do not carry real semantic meaning. Replace `hash_embedding`
for a real embedding model later.

### Confidence calibration

The unseen eval found the runbook quoting a *wrong* cause at 0.9
confidence for failures it had never seen (a 429 got the
double-charge cause). Now, for keyword retrieval, a runbook match
is only "strong" when an incident keyword shares a token with the
*error text* (error field + span error texts), beyond the service
name — generic span-name tokens like "reserve" do not count. A
weak match still cites the closest runbook, but at 0.6 with a
warning appended to the cause. Gateway-report-only cases stay at
0.75; strong matches with spans stay at 0.9. The pgvector path
keeps 0.9/0.75 (it does not report matched keywords).

## Tests and evals

All run from `microlens-starter/` with `.venv-ai/bin/python`.
No test makes a network call or needs a real key or a live
database — env is scrubbed and temp trace-store paths are used,
so the real `data/` store is never touched by tests.

| File | What it checks | Result (2026-11-21) |
|---|---|---|
| `test_mcp.py` | MCP server: tools/list has all three tools, diagnose_trace on the payments timeout returns payments + INC-001 at 0.9 with span-pay-1, get_trace on an unknown id returns the error object, list_incidents returns 10 | pass |
| `test_diagnose.py` | 5 checkpoint cases (payments timeout, inventory stale, orders db-slow, gateway-only, no-evidence) | 5/5 |
| `test_llm.py` | Gemini + NVIDIA/Groq chain: no key → None, mocked Gemini used, bad JSON → None, graph wiring records provider, exception → runbook fallback, chain order, 400 retry, fenced JSON | pass |
| `test_store.py` | report survives restart, span log right-trace-only + corrupt line skipped, diagnose-by-trace_id cites stored span at 0.9, GET /traces + 404, unknown trace → no service at 0.2, caller evidence wins | pass |
| `test_pgvector.py` | no DATABASE_URL → keyword, unreachable Postgres → keyword + failure remembered, fake pgvector connection → ranked incidents, seed issues extension + table + 10 upserts, hash embeddings deterministic 128-dim unit-norm | pass |
| `eval_10.py` | 10 seeded incidents | 10/10 |
| `eval_unseen.py` | 5 NEW failures not in the seed data | service 5/5, evidence 5/5, cause grounded 0/5 |

`eval_10.py` is a **regression check on known failures** — the
cases were written from the same 10 incidents retrieval searches.
It proves the service does not regress, not that it handles
failures it has never seen.

`eval_unseen.py` is the honest one: payments rate-limited 429,
inventory DB connection refused, orders 503, inventory deadlock,
unknown notifications service. The service names all 5 correctly
with the right span IDs, but the quoted cause comes from the
closest same-service runbook — a different failure mode — so those
cases are capped at 0.6 confidence with a warning. That is the
runbook path's real limit, and it is what the LLM step exists for:
with a key set, the model writes a cause from the error text
instead of quoting a mismatched runbook. Results in
`eval_10_results.json` / `eval_unseen_results.json`.

Run everything at once: `bash scripts/check-all.sh` from
`microlens-starter/`.
