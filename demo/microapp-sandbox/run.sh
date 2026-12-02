#!/usr/bin/env bash
# Build and start the microapp sandbox demo.
#   demo/microapp-sandbox/run.sh [on|isolated|off]      (default: on)
#   on: sandboxed; isolated: existing per-call process, no sandbox; off: today's default
# Set CONTAINER_ENGINE=podman to use Podman instead of Docker.
set -euo pipefail

mode="${1:-on}"
case "$mode" in on|isolated|off) ;; *) echo "usage: $0 [on|isolated|off]" >&2; exit 2 ;; esac
engine="${CONTAINER_ENGINE:-docker}"
name="pytincture-sandbox-demo"
port="${DEMO_PORT:-8765}"
root="$(cd "$(dirname "$0")/../.." && pwd)"

"$engine" build -t "$name" -f "$root/demo/microapp-sandbox/Containerfile" "$root"
"$engine" rm -f "$name" >/dev/null 2>&1 || true
# --init reaps orphaned processes, which a Python PID 1 does not.
"$engine" run -d --init --name "$name" -p "127.0.0.1:$port:8000" \
  -e DEMO_SANDBOX="$mode" \
  -e DEMO_SECRET_TOKEN="demo-secret-env-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')" \
  -e DEMO_SYSTEM_API_URL="http://127.0.0.1:8000/healthz" \
  "$name" >/dev/null

for _ in $(seq 60); do
  if curl -fsS "http://127.0.0.1:$port/demo/status" 2>/dev/null; then
    echo
    echo "Open http://127.0.0.1:$port/ and wait for 'Platform ready', then install:"
    echo "  $engine exec $name python /demo/install.py"
    exit 0
  fi
  sleep 1
done
"$engine" logs "$name" >&2
exit 1
