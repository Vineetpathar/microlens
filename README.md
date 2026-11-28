# MicroLens — AI incident copilot for microservices

Three NestJS services take a fake order. When one breaks, a Python
FastAPI + LangGraph service names the failing service, cites the
trace evidence, and suggests a fix from a past incident — in a
React demo page you can click through in a minute.

## Ship status — 2026-11-29

**Works, verified by `bash scripts/check-all.sh` (see "Checks" below):**
typecheck for all 4 NestJS apps, smoke test (happy path + payments
timeout → 502), `test_diagnose.py` 5/5, `test_llm.py` (Gemini +
NVIDIA/Groq fallback chain, all mocked), `test_mcp.py` (MCP server,
4 checks), `test_store.py` (trace store), `test_dotenv.py` (.env
loader), `test_pgvector.py` (keyword fallback + mocked pgvector),
`eval_10.py` 10/10, `eval_unseen.py` 5/5 on service+evidence, web
production build (30 modules).

**Fixed 2026-11-29 (from a local re-test):**
- Unknown trace no longer cites unrelated incidents — `POST
  /diagnose` with no evidence returns `retrieved_incident_ids: []`
  at confidence 0.2.
- `POST /inject-failure` now validates target+mode and returns 400
  for anything other than payments:timeout, inventory:stale,
  orders:db-slow.
- Port checks in `dev-all.sh` / `smoke.sh` now fall back to `lsof`
  / `netstat` when `ss` is not available (macOS).
- The AI service now loads `.env` on startup (see
  `ai-service/app/dotenv.py`) and logs a clear warning when no LLM
  key is set; exported variables still win over `.env`.

**What changed in this run (2026-11-21):**
- Trace store added — `POST /diagnose {"trace_id": ...}` alone now
  works. The gateway reports failures to the AI service (SQLite,
  `data/traces.db`) and every service writes its spans to a shared
  JSONL log (`data/spans.jsonl`). Live inject now cites real span
  IDs at 0.9 instead of always 0.75 with no spans.
- Free-LLM fallback added — Gemini first, then NVIDIA NIM, then
  Groq, all free tiers, then the runbook. Same guardrails: the model
  never names the service and never invents span IDs.
- pgvector retrieval added, optional — with Postgres up and
  `DATABASE_URL` set it uses pgvector (hash embeddings; see the
  honest limit below), otherwise keyword retrieval. No Docker needed
  for the default run.
- Confidence calibration fixed — the unseen eval found the runbook
  quoting a *wrong* cause at 0.9 for failures it had never seen
  (a 429 got the double-charge cause). A runbook match that shares
  no keyword with the error text is now capped at 0.6 with a warning.
- Inventory stale stock is now a real failure end to end (the
  service marks the span as an error and the gateway returns a 502
  naming inventory) instead of silently completing the order.
- Live end-to-end verified 2026-11-21 with `npm run dev:all`:
  all three injectable failures diagnose correctly by trace_id
  alone (payments timeout → payments + INC-001, inventory stale →
  inventory + INC-002, orders db-slow → orders + INC-003, each
  0.9 with a real span ID cited), and the diagnosis survives an
  AI-service restart (trace store persists). Two bugs found only
  by that live run and fixed: (1) span service names were
  "payments-service"/"orders-service"/"inventory-service" while
  the gateway and seed data use "payments"/"orders"/"inventory",
  so live diagnoses named "payments-service" and matched no
  runbook — `initTracing` now uses the short names; (2) span
  error messages were "HttpException: Http Exception" and the
  gateway reported only "payments failed", so the error text
  contained no failure-mode keyword — services now put the real
  error on the span and the gateway reports the downstream detail
  error ("payments gateway timeout"). Also fixed: `evidence_source`
  used to claim "gateway-report" for a bare trace_id with no
  evidence at all; it now says "none".
- Process hygiene fixed: `npx tsx` spawns the real server as a
  child process, so `kill $!` left orphan servers behind that
  silently answered later runs with stale code — `smoke.sh` and
  `dev-all.sh` now kill the whole process group (`set -m`,
  `kill -- -$pid`) and refuse to start if a port is already
  listening.
- One-command run (`npm run dev:all`) and one-command checks
  (`npm run check`) added; README rewritten as a ship README.

**Still needs a human:**
- A free LLM key to test a *live* LLM call (Gemini via AI Studio,
  NVIDIA via build.nvidia.com, or Groq via console.groq.com).
  Everything LLM-related so far is verified with mocked responses
  only — no live LLM success is claimed.
- The 60–90s demo recording. The script is ready at
  `../microlens-demo-script.md` (~75s, about a 10-minute job).
  It was revised 2026-11-21 and describes the current live-inject
  behaviour: live inject cites a real span ID at confidence 0.9.
- No Postgres in this environment (Docker is not installed here), so
  the pgvector path is tested with a fake connection only — not
  against a live database. Run `python ai-service/seed_pgvector.py`
  with `docker compose up -d` to try it for real.

## Run it — one command

```bash
npm run dev:all
# Demo page:   http://localhost:5173
# Gateway:     http://localhost:3000
# AI service:  http://localhost:8000
# Ctrl-C stops everything. Logs: /tmp/microlens-*.log
```

Or step by step (same thing `dev:all` does):

```bash
npm install --legacy-peer-deps   # OTel v2 peer-range conflict; see below
python3 -m venv .venv-ai && .venv-ai/bin/pip install -r ai-service/requirements.txt
.venv-ai/bin/uvicorn app.main:app --app-dir ai-service --port 8000
npm run dev:orders & npm run dev:payments & npm run dev:inventory & npm run dev:gateway
cd web && npm install && npm run dev   # -> http://localhost:5173
```

Quirks, both documented here because a fresh clone will hit them:
`npm install` needs `--legacy-peer-deps` (the OpenTelemetry v2
packages declare conflicting peer ranges for `@opentelemetry/api`),
and `tsx` needs the per-app tsconfig passed explicitly for
decorators (already baked into the `dev:*` scripts).

## Try a failure

```bash
curl -X POST localhost:3000/inject-failure \
  -H 'Content-Type: application/json' \
  -d '{"target":"payments","mode":"timeout"}'
curl -X POST localhost:3000/orders \
  -H 'Content-Type: application/json' \
  -d '{"item":"headphones","qty":1,"amount":4999}'
# -> 502 {"error":"payments failed","failingService":"payments","traceId":"..."}
curl -X POST localhost:3000/reset-failure
```

Then diagnose it by trace_id alone — the trace store does the rest:

```bash
curl -X POST localhost:8000/diagnose \
  -H 'Content-Type: application/json' \
  -d '{"trace_id":"<traceId from the 502>"}'
# -> {"failing_service":"payments","evidence_span_ids":["<real span id>"],
#     "likely_cause":"...","suggested_fix":"...","confidence":0.9,
#     "retrieved_incident_ids":["INC-001"],"llm_used":false,
#     "llm_provider":null,"retrieval_source":"keyword",
#     "evidence_source":"trace-store"}
```

Failure modes: `payments: timeout` (6s hang, then 504),
`inventory: stale` (returns stale:true, stock -1 — the gateway
treats it as a 502 naming inventory), `orders: db-slow` (3s, then
500). Or click "Inject payments failure" in the demo page, which
does the same thing and shows the timeline + diagnosis card.

## MCP server

The diagnosis graph is also an MCP server (`ai-service/app/mcp_server.py`,
official `mcp` Python SDK v2, stdio transport, server name `microlens`),
so an MCP client can call it without the HTTP service running. The
tools reuse the graph, the trace store and the incident loader — no
duplicated diagnosis logic.

```bash
# From ai-service/ (the client spawns it over stdio):
python -m app.mcp_server
```

Claude Desktop config (`claude_desktop_config.json`):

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

Tools: `diagnose_trace(trace_id, failing_service?, error?, spans?)`,
`get_trace(trace_id)`, `list_incidents()`. Tested in
`ai-service/test_mcp.py` (in-memory, no network) and with a real
stdio smoke test against a live MCP client. No key needed; with no
key the diagnosis comes from the runbook with `llm_used: false`.

## How it works

```
React demo page (:5173)
        │  POST /diagnose {trace_id}  /  GET /traces/{trace_id}
NestJS gateway (:3000) ── orders :3001 / payments :3002 / inventory :3003
        │  OpenTelemetry spans -> data/spans.jsonl (file exporter)
        │  failure reports    -> POST /traces (SQLite, data/traces.db)
        ▼
Python FastAPI + LangGraph (:8000), collect -> correlate -> retrieve -> diagnose
  ├─ collect:    evidence from the caller, else the trace store by trace_id
  ├─ correlate:  failing service from the error spans (preferring the
  │              service the gateway blamed), else the gateway report
  ├─ retrieve:   pgvector when Postgres is up, else keyword retrieval
  │              over seed/incidents.json (10 incidents + runbooks)
  └─ diagnose:   structured JSON only — failing_service,
                 evidence_span_ids, likely_cause, suggested_fix,
                 confidence, retrieved_incident_ids, llm_used
Postgres + pgvector (optional) · Redis (optional) · Docker Compose
```

The anti-hallucination rules are the point of the project, and they
are enforced in code, not just documented: the LLM never names the
failing service (correlation does that), span IDs are only ever cited
when they were actually observed (a missing store entry means "no
evidence", confidence 0.2), and any LLM failure falls back to the
runbook diagnosis. The diagnosis is deterministic with no key set.

## The LLM, honestly

No key is needed to run anything. With no key, `llm_used` is `false`
and the cause + fix come from the retrieved runbook. With a free key
exported in your shell, the diagnose node tries, in order: Gemini
(`GEMINI_API_KEY`, `gemini-3.8-flash` via Google AI Studio),
NVIDIA NIM (`NVIDIA_API_KEY`, `nvidia/llama-3.1-nemotron-70b-instruct`
via build.nvidia.com), Groq (`GROQ_API_KEY`,
`llama-3.3-70b-versatile` via console.groq.com). All three have free
tiers with no credit card; limits and model lists rotate, so check
the provider page. The model writes only the cause + fix for the
already-correlated service, constrained to the same structured JSON,
confidence clamped to 0.9. No key is stored anywhere in this repo —
copy `.env.example` to `.env` and set a key there (the AI service
loads `.env` on startup, exported variables win), or export a key
per shell. The NestJS services need no keys: their service URLs
have localhost defaults and are set by environment variables only.
See `ai-service/app/llm.py` and `ai-service/test_llm.py` (mocked).

## Retrieval: keyword vs pgvector

Default is keyword retrieval over `seed/incidents.json` — no
database, no network, deterministic. With Postgres running
(`docker compose up -d`, `DATABASE_URL` set), seed it with
`python ai-service/seed_pgvector.py` and the service uses pgvector
instead (`retrieval_source: "pgvector"` in the response); any
failure (no driver, no server) falls back to keyword, and the
failure is remembered for the rest of the process so a down
database never slows down every diagnosis.

Honest limit: the pgvector embeddings are deterministic *hash*
embeddings (128-dim, token-hashed, unit-norm) — no model, no API
key. They prove the plumbing (schema, seeding, vector query) works;
they do not carry real semantic meaning. Swap `hash_embedding` in
`app/pgvector_retrieval.py` for a real embedding model later.

## Evals — read the numbers the way they are labelled

- `python ai-service/eval_10.py` → **10/10** on the 10 seeded
  incidents. This is a *regression check on known failures*: the
  cases were written from the same 10 incidents retrieval searches.
  It proves the service does not regress, not that it handles
  failures it has never seen.
- `python ai-service/eval_unseen.py` → **5/5 on service+evidence,
  0/5 on cause grounded**. Five brand-new failures (payments 429,
  inventory DB connection refused, orders 503, inventory deadlock,
  unknown notifications service) are all named correctly with the
  right span IDs — but the quoted cause comes from the closest
  same-service runbook, which describes a *different* failure mode.
  Since the calibration fix, those cases are capped at 0.6
  confidence with a warning in the cause text. That is the runbook
  path's real limit, and it is exactly what the LLM step exists for:
  with a key set, the model can write a cause from the error text
  instead of quoting a mismatched runbook.
- Results are in `ai-service/eval_10_results.json` and
  `ai-service/eval_unseen_results.json`.

## What is here

- `apps/gateway` — orchestrates create-order → charge → reserve,
  owns `/inject-failure`, reports failures to the AI service's
  trace store, returns the failing service + `traceId` on error.
- `apps/orders-service`, `apps/payments-service`,
  `apps/inventory-service` — one happy-path endpoint each, plus
  the failure behaviour above. All four write spans to the shared
  span log via a file exporter in `apps/*/src/tracing.ts`.
- `ai-service/` — FastAPI + LangGraph (`app/graph.py`,
  `collect → correlate → retrieve → diagnose`), LLM chain
  (`app/llm.py`), trace store (`app/store.py`), retrieval
  (`app/retrieval.py`, `app/pgvector_retrieval.py`,
  `seed_pgvector.py`), tests + evals.
- `web/` — React + Vite demo page: preset traces, paste-a-trace,
  live inject via the gateway, timeline + diagnosis card.
- `seed/incidents.json` — 10 past incidents + runbooks.
- `docker-compose.yml` — Postgres+pgvector and Redis (optional).
- `scripts/` — `dev-all.sh` (start everything), `check-all.sh`
  (run every check), `smoke.sh` (live happy path + payments
  timeout).

## Checks

```bash
npm run check          # everything: typecheck, smoke, all Python
                       # tests + both evals, web build
npm run typecheck      # tsc --noEmit for all four apps
npm run smoke          # boots all four apps, happy path + payments
                       # timeout, asserts the 502 names payments
.venv-ai/bin/python ai-service/test_diagnose.py
.venv-ai/bin/python ai-service/test_llm.py
.venv-ai/bin/python ai-service/test_mcp.py
.venv-ai/bin/python ai-service/test_store.py
.venv-ai/bin/python ai-service/test_dotenv.py
.venv-ai/bin/python ai-service/test_pgvector.py
.venv-ai/bin/python ai-service/eval_10.py
.venv-ai/bin/python ai-service/eval_unseen.py
```

## Limits / next steps (in order)

1. **Demo recording** (60–90s) — script ready, ~10 minutes.
2. **Live LLM test** — needs a free key; mocked only so far.
3. **Live pgvector test** — needs Docker/Postgres; mocked only so far.
4. **Real trace ingestion** — the span log is a file, not an OTLP
   collector; a Jaeger/OTLP exporter would make this work for any
   stack, not just these four services.
5. **Real embeddings** — replace hash embeddings with a model.

## Resume bullet (use once the demo is recorded)

> Built an AI incident copilot across 3 NestJS microservices that
> diagnoses failures from OpenTelemetry traces, citing the failing
> service and evidence span IDs, with a Python FastAPI + LangGraph
> service (RAG over past incidents, free-LLM fallback chain) and a
> React demo. 10/10 regression eval on seeded incidents; unseen
> failures named correctly with confidence capped when the runbook
> does not match.
