#!/usr/bin/env bash
# Start a backend with the given engine (model|real), run the OTel smoke against it, stop it.
# Needs `make otel-up` first. Usage: scripts/otel_smoke_ci.sh real
set -euo pipefail
cd "$(dirname "$0")/.."
export ENGINE="${1:?usage: otel_smoke_ci.sh model|real}"
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 LUMINAR_OTLP_TRACE_PCT=100 LUMINAR_SEED=1
if curl -s -o /dev/null http://localhost:8000/; then
  echo "port 8000 is already serving something; stop it first" >&2
  exit 1
fi
log="$(mktemp)"
uv run uvicorn backend.main:app --port 8000 >"$log" 2>&1 &
backend=$!
trap 'kill $backend 2>/dev/null || true; wait $backend 2>/dev/null || true; rm -f "$log"' EXIT
for _ in $(seq 60); do
  curl -sf http://localhost:8000/api/otel/status >/dev/null && break
  kill -0 $backend 2>/dev/null || { cat "$log"; exit 1; }
  sleep 0.5
done
uv run python scripts/otel_smoke.py || { tail -40 "$log"; exit 1; }
