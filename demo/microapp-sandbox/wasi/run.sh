#!/usr/bin/env bash
# Compare with WASI: run similar checks under Wasmtime, inside the demo container.
#   docker exec pytincture-sandbox-demo bash /demo/wasi/run.sh
set -euo pipefail
W="${HOME}/wasi-runtime"
[ -x "$W/wasmtime" ] || python /demo/wasi/fetch.py "$W"
mkdir -p "${HOME}/wasi-scratch"
# Only the stdlib, a scratch folder, the probe and site-packages are mapped in.
run() { "$W/wasmtime" run --dir "$W/python/lib::/lib" --dir "${HOME}/wasi-scratch::/scratch" \
        --dir /demo/wasi::/code --dir /usr/local/lib/python3.13/site-packages::/site \
        "$W/python/python.wasm" "$@"; }
run /code/wasi_probe.py 2>/dev/null
for i in 1 2 3; do
  start=$(date +%s%N); run -c pass; end=$(date +%s%N)
  echo "cold start $i: $(( (end - start) / 1000000 )) ms"
done
