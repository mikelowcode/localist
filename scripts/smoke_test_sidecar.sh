#!/usr/bin/env bash
# Smoke-test the frozen localist-sidecar: start `backend` (port 8001) and
# `mcp` (port 8003), wait until both answer /health, check the backend
# process has not loaded any OCR library (Vision, pypdfium2, Pillow — only
# localist-mcp uses them; see backend/packaging/localist-sidecar.spec),
# then stop both.
#
# Runs in a throwaway folder with its own data root, so it never reads a
# developer's .env or touches real Localist data: the backend's settings
# also load a .env from the current directory.
#
# Usage: scripts/smoke_test_sidecar.sh <path/to/localist-sidecar executable>
#   e.g. backend/packaging/dist/localist-sidecar/localist-sidecar
#   or   Localist.app/Contents/Resources/localist-sidecar/localist-sidecar
# Needs ports 8001 and 8003 free (quit Localist first).

set -euo pipefail

EXE="${1:?usage: smoke_test_sidecar.sh <path/to/localist-sidecar>}"
EXE="$(cd "$(dirname "$EXE")" && pwd)/$(basename "$EXE")"
[ -x "$EXE" ] || { echo "error: $EXE is not executable" >&2; exit 1; }

for port in 8001 8003; do
  if lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null 2>&1; then
    echo "error: port $port is in use (is Localist running?)" >&2
    exit 1
  fi
done

WORK="$(mktemp -d)"
PIDS=()
cleanup() {
  for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

mkdir -p "$WORK/root" "$WORK/logs"
cd "$WORK"
export LOCALIST_BACKEND_ROOT="$WORK/root" LOCALIST_LOG_DIR="$WORK/logs"
export LOCALIST_MCP_UPLOAD_ROOT="$WORK/root" LOCALIST_MCP_PROJECT_ROOT="$WORK/root"

"$EXE" backend >"$WORK/backend.out" 2>&1 & BPID=$!; PIDS+=("$BPID")
"$EXE" mcp     >"$WORK/mcp.out"     2>&1 & MPID=$!; PIDS+=("$MPID")

fail() {
  echo "error: $1" >&2
  for f in "$WORK"/logs/*.log "$WORK"/*.out; do
    [ -s "$f" ] && { echo "--- $(basename "$f")" >&2; tail -20 "$f" >&2; }
  done
  exit 1
}

wait_health() {  # name port pid
  for _ in $(seq 1 60); do
    kill -0 "$3" 2>/dev/null || fail "$1 exited during startup"
    curl -sf -o /dev/null -m 2 "http://127.0.0.1:$2/health" && { echo "ok: $1 answers /health on $2"; return; }
    sleep 1
  done
  fail "$1 did not answer /health on $2 within 60s"
}
wait_health backend 8001 "$BPID"
wait_health mcp 8003 "$MPID"

loaded=$(lsof -p "$BPID" 2>/dev/null | grep -iE 'PIL/|pypdfium|/objc/|Vision|_imaging' || true)
[ -z "$loaded" ] || fail "the backend process loaded OCR libraries:
$loaded"
echo "ok: backend process has no OCR libraries loaded"
