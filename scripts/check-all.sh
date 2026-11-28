#!/usr/bin/env bash
# MicroLens — run every check in one command (no Docker needed).
#
#   bash scripts/check-all.sh
#
# Typecheck (4 NestJS apps), smoke test (live services), all Python
# tests + both evals (diagnose, LLM chain, MCP server, trace store,
# pgvector, eval_10, eval_unseen), and the web production build. Exits non-zero
# on the first failure. Postgres/pgvector is exercised with a fake
# connection only — a live database is never required here.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

fail() { echo "CHECK FAILED: $*" >&2; exit 1; }

[ -d node_modules ] || npm install --legacy-peer-deps >/dev/null || fail "npm install"
[ -d .venv-ai ] || python3 -m venv .venv-ai
# Install (or top up) the AI-service deps when uvicorn is missing or
# when a dep added since the venv was created (e.g. mcp) is absent.
[ -x .venv-ai/bin/uvicorn ] && .venv-ai/bin/python -c "import mcp" 2>/dev/null || .venv-ai/bin/pip install -q -r ai-service/requirements.txt || fail "pip install ai-service/requirements.txt"

echo "== typecheck =="; npm run typecheck || fail typecheck
echo "== smoke =="; npm run smoke || fail smoke
echo "== test_diagnose =="; .venv-ai/bin/python ai-service/test_diagnose.py || fail test_diagnose
echo "== test_llm =="; .venv-ai/bin/python ai-service/test_llm.py || fail test_llm
echo "== test_mcp =="; .venv-ai/bin/python ai-service/test_mcp.py || fail test_mcp
echo "== test_store =="; .venv-ai/bin/python ai-service/test_store.py || fail test_store
echo "== test_dotenv =="; .venv-ai/bin/python ai-service/test_dotenv.py || fail test_dotenv
echo "== test_pgvector =="; .venv-ai/bin/python ai-service/test_pgvector.py || fail test_pgvector
echo "== eval_10 =="; .venv-ai/bin/python ai-service/eval_10.py || fail eval_10
echo "== eval_unseen =="; .venv-ai/bin/python ai-service/eval_unseen.py || fail eval_unseen
echo "== web build =="; (cd web && ([ -d node_modules ] || npm install >/dev/null) && npm run build) || fail "web build"

echo; echo "ALL CHECKS PASSED"
