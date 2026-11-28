# MicroLens — demo page (React + Vite)

The demo UI for the AI service. Paste a trace, use a preset, or
inject a live failure against the NestJS gateway and watch the diagnosis
appear with its evidence.

## Run it

```bash
# One command from microlens-starter/ (starts everything):
npm run dev:all
# -> http://localhost:5173 (gateway :3000, AI service :8000)

# Or step by step:
# Terminal 1 — the four NestJS services (from microlens-starter/)
npm install --legacy-peer-deps
npm run dev:orders & npm run dev:payments & npm run dev:inventory & npm run dev:gateway

# Terminal 2 — the AI service
python3 -m venv .venv-ai && .venv-ai/bin/pip install -r ai-service/requirements.txt
.venv-ai/bin/uvicorn app.main:app --app-dir ai-service --port 8000

# Terminal 3 — this page
cd web && npm install && npm run dev
# -> http://localhost:5173
```

## What it does

- **Live inject** — POSTs `/inject-failure` to the gateway, places an
  order, then diagnoses by trace_id alone: the gateway reported the
  failure to the AI service's trace store and the services wrote
  their spans to the shared span log, so a live run cites the real
  error span IDs at confidence 0.9. If the store has nothing for
  the trace, the page falls back to the gateway 502 (0.75, no spans
  cited) and says so.
- **Preset traces** — the three checkpoint payloads (payments
  timeout, inventory stale, orders DB slow) with real span IDs. Those
  diagnose at confidence 0.9 with the span ID cited.
- **Paste a trace** — any `POST /diagnose` payload as JSON.
- The diagnosis card shows the failing service, confidence, cause,
  fix, cited span IDs, retrieved incidents, whether an LLM was used
  (and which provider), the retrieval source (keyword/pgvector), and
  the evidence source.

## Evals (see `ai-service/eval_10.py` and `ai-service/eval_unseen.py`)

Run them from `microlens-starter/` with the venv python.
`eval_10.py` scores the 10 seeded incidents (regression check on
known failures — 10/10, measured 2026-11-18 and re-run since).
`eval_unseen.py` scores 5 brand-new failures: service+evidence 5/5,
cause grounded 0/5 — the quoted cause comes from the closest
same-service runbook, which is a different failure mode, and those
cases are capped at 0.6 confidence with a warning. Quote the numbers
in `ai-service/eval_10_results.json` /
`ai-service/eval_unseen_results.json`, not round numbers from memory.

## Still to do

- Record the 60–90s demo: inject payments-timeout → 502 → diagnosis
  card appears. The live-inject button above is the script for it
  (script at `../microlens-demo-script.md` — note it still describes
  the old live behaviour of 0.75 with no spans; live inject now
  cites real span IDs at 0.9).
- Live LLM test (needs a free key; mocked only so far) and live
  pgvector test (needs Docker/Postgres; mocked only so far).
