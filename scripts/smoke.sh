#!/usr/bin/env bash
# MicroLens smoke test: boots all 4 apps, happy path + payments-timeout,
# asserts the 502 names payments and carries a traceId, then stops everything.
#
# Cleanup note (learned the hard way): `npx tsx` spawns the real server
# as a *child* node process, so `kill $!` only kills the wrapper and the
# server survives as an orphan — which then silently answers later runs
# on the same ports with stale code. So this script runs with job
# control (`set -m`, one process group per background job) and kills
# the whole group (`kill -- -$pid`). It also refuses to start if any
# of the ports is already listening, so a stale process can never
# masquerade as a fresh one.
set -u
set -m
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
pids=()
cleanup() { for p in "${pids[@]}"; do kill -- "-$p" 2>/dev/null; done; wait 2>/dev/null; }
trap cleanup EXIT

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

for port in 3000 3001 3002 3003; do
  if port_in_use "$port"; then
    echo "FAILED: port $port is already in use — a stale MicroLens process is still running:" >&2
    port_listeners "$port"
    echo "Kill it first (kill the PID above), then re-run." >&2
    exit 1
  fi
done

npx tsx --tsconfig apps/orders-service/tsconfig.json apps/orders-service/src/main.ts > /tmp/ml-orders.log 2>&1 & pids+=($!)
npx tsx --tsconfig apps/payments-service/tsconfig.json apps/payments-service/src/main.ts > /tmp/ml-payments.log 2>&1 & pids+=($!)
npx tsx --tsconfig apps/inventory-service/tsconfig.json apps/inventory-service/src/main.ts > /tmp/ml-inventory.log 2>&1 & pids+=($!)
npx tsx --tsconfig apps/gateway/tsconfig.json apps/gateway/src/main.ts > /tmp/ml-gateway.log 2>&1 & pids+=($!)
for port in 3001 3002 3003 3000; do
  for i in $(seq 1 30); do curl -sf "http://localhost:$port/health" >/dev/null 2>&1 && break; sleep 0.5; done
  curl -sf "http://localhost:$port/health" >/dev/null 2>&1 || { echo "FAILED: nothing on :$port (see /tmp/ml-*.log)"; exit 1; }
done
echo "--- happy path ---"
curl -sf -X POST localhost:3000/orders -H 'Content-Type: application/json' -d '{"item":"headphones","qty":1,"amount":4999}' || { echo "FAIL: happy path"; exit 1; }
echo
echo "--- inject payments timeout ---"
curl -sf -X POST localhost:3000/inject-failure -H 'Content-Type: application/json' -d '{"target":"payments","mode":"timeout"}' >/dev/null
code=$(curl -s -o /tmp/ml-fail.json -w '%{http_code}' -X POST localhost:3000/orders -H 'Content-Type: application/json' -d '{"item":"headphones","qty":1,"amount":4999}')
echo "status=$code body=$(cat /tmp/ml-fail.json)"
grep -q '"failingService":"payments"' /tmp/ml-fail.json && grep -q '"traceId"' /tmp/ml-fail.json && [ "$code" = "502" ] \
  || { echo "FAIL: expected 502 naming payments with traceId"; exit 1; }
curl -sf -X POST localhost:3000/reset-failure >/dev/null
echo "SMOKE OK"
