#!/usr/bin/env bash
# MicroLens — start everything in one command.
#
#   bash scripts/dev-all.sh
#
# Starts the 4 NestJS apps (:3000–:3003), the AI service (:8000) and
# the demo page (:5173), waits until each answers /health, prints the
# URLs, and keeps running until Ctrl-C (which stops everything).
# No Docker needed. Postgres is optional: without DATABASE_URL the AI
# service uses keyword retrieval; with `docker compose up -d` + a
# DATABASE_URL it uses pgvector (see ai-service/README.md).
#
# Cleanup note: `npx tsx` spawns the real server as a *child* node
# process, so `kill $!` only kills the wrapper and the server
# survives as an orphan. This script runs with job control (`set -m`,
# one process group per background job) and kills the whole group
# (`kill -- -$pid`), and refuses to start if any port is already
# listening, so a stale process can never masquerade as a fresh one.
set -u
set -m
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

pids=()
cleanup() {
  echo; echo "Stopping MicroLens…"
  for p in "${pids[@]}"; do kill -- "-$p" 2>/dev/null; done
  wait 2>/dev/null
  echo "Stopped."
}
trap cleanup EXIT INT TERM

need() { command -v "$1" >/dev/null 2>&1 || { echo "Missing: $1" >&2; exit 1; }; }
need node; need npm; need python3

# Port check, cross-platform: `ss` is Linux-only, so fall back to
# `lsof` (macOS) then `netstat`. Without a checker the test silently
# passes and a stale process masquerades as a fresh one, so if none
# of the three exists, fail loudly instead of guessing.
port_in_use() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltn 2>/dev/null | grep -q ":$port "
  elif command -v lsof >/dev/null 2>&1; then
    lsof -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1
  elif command -v netstat >/dev/null 2>&1; then
    netstat -ltn 2>/dev/null | grep -q ":$port "
  else
    echo "FAILED: no ss, lsof or netstat available to check port $port" >&2
    exit 1
  fi
}
port_listeners() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltnp 2>/dev/null | grep ":$port " >&2
  elif command -v lsof >/dev/null 2>&1; then
    lsof -iTCP:"$port" -sTCP:LISTEN >&2
  elif command -v netstat >/dev/null 2>&1; then
    netstat -ltnp 2>/dev/null | grep ":$port " >&2
  fi
}

for port in 3000 3001 3002 3003 8000 5173; do
  if port_in_use "$port"; then
    echo "FAILED: port $port is already in use — a stale MicroLens process is still running:" >&2
    port_listeners "$port"
    echo "Kill it first (kill the PID above), then re-run." >&2
    exit 1
  fi
done

[ -d node_modules ] || { echo "Installing NestJS deps (npm install --legacy-peer-deps)…"; npm install --legacy-peer-deps >/dev/null || exit 1; }
[ -d .venv-ai ] || python3 -m venv .venv-ai
[ -x .venv-ai/bin/uvicorn ] || .venv-ai/bin/pip install -q -r ai-service/requirements.txt
[ -d web/node_modules ] || (cd web && npm install >/dev/null || exit 1)

echo "Starting AI service on :8000…"
.venv-ai/bin/uvicorn app.main:app --app-dir ai-service --port 8000 > /tmp/microlens-ai.log 2>&1 &
pids+=($!)
echo "Starting NestJS services on :3001–:3003 and gateway :3000…"
npx tsx --tsconfig apps/orders-service/tsconfig.json apps/orders-service/src/main.ts > /tmp/microlens-orders.log 2>&1 & pids+=($!)
npx tsx --tsconfig apps/payments-service/tsconfig.json apps/payments-service/src/main.ts > /tmp/microlens-payments.log 2>&1 & pids+=($!)
npx tsx --tsconfig apps/inventory-service/tsconfig.json apps/inventory-service/src/main.ts > /tmp/microlens-inventory.log 2>&1 & pids+=($!)
npx tsx --tsconfig apps/gateway/tsconfig.json apps/gateway/src/main.ts > /tmp/microlens-gateway.log 2>&1 & pids+=($!)
echo "Starting demo page on :5173…"
(cd web && exec node node_modules/vite/bin/vite.js --port 5173 > /tmp/microlens-web.log 2>&1) &
pids+=($!)

for port in 3000 3001 3002 3003 8000; do
  for _ in $(seq 1 40); do curl -sf "http://localhost:$port/health" >/dev/null 2>&1 && break; sleep 0.5; done
  curl -sf "http://localhost:$port/health" >/dev/null 2>&1 || { echo "FAILED: nothing on :$port (see /tmp/microlens-*.log)"; exit 1; }
done
for _ in $(seq 1 40); do curl -sf "http://localhost:5173/" >/dev/null 2>&1 && break; sleep 0.5; done

echo
echo "MicroLens is up:"
echo "  Demo page:   http://localhost:5173"
echo "  Gateway:     http://localhost:3000  (POST /orders, POST /inject-failure)"
echo "  AI service:  http://localhost:8000  (POST /diagnose, GET /health)"
echo "  Logs:        /tmp/microlens-{ai,orders,payments,inventory,gateway,web}.log"
echo "  Try:         curl -X POST localhost:3000/inject-failure -H 'Content-Type: application/json' -d '{\"target\":\"payments\",\"mode\":\"timeout\"}'"
echo "               then place an order, then open the demo page and click 'Inject payments failure'."
echo "  Stop:        Ctrl-C"
echo
wait
