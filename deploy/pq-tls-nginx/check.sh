#!/usr/bin/env bash
# Local handshake check for the hybrid TLS proxy path (#433).
#
#   deploy/pq-tls-nginx/check.sh [require|prefer|all]
#
# Runs PyTincture, this Nginx image and HAProxy (standing in for the NLB, with
# proxy protocol v2) in one Podman pod, then makes real TLS handshakes from a
# client container and reads the negotiated group from Nginx's access log.
# Needs podman and uv. Removes everything it creates on exit.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
MODES=${1:-all}
case "$MODES" in
    all) MODES="require prefer" ;;
    require|prefer) ;;
    *) echo "usage: $0 [require|prefer|all]" >&2; exit 2 ;;
esac

NET=pqtls-check
POD=pqtls-check-pod
CLIENT=pqtls-check-client
SUBNET=10.89.77.0/24
POD_IP=10.89.77.10
CLIENT_IP=10.89.77.20
WORK=$(mktemp -d)
FAILED=0

cleanup() {
    podman rm -f "$CLIENT" >/dev/null 2>&1 || true
    podman pod rm -f "$POD" >/dev/null 2>&1 || true
    podman network rm -f "$NET" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT
cleanup_quiet() { podman pod rm -f "$POD" >/dev/null 2>&1 || true; }

pass() { echo "  PASS  $*"; }
fail() { echo "  FAIL  $*"; FAILED=1; }

echo "Building images"
(cd "$ROOT" && uv build --wheel -q -o "$WORK/app" \
    && uv export --frozen --no-dev --no-emit-project -q -o "$WORK/app/requirements.txt")
cp "$HERE/check/service.py" "$WORK/app/"
podman build -q -t pq-tls-nginx:check "$HERE" >/dev/null
podman build -q -t pq-tls-check-app -f "$HERE/check/app.Containerfile" "$WORK/app" >/dev/null
podman build -q -t pq-tls-check-client -f "$HERE/check/client.Containerfile" "$HERE/check" >/dev/null

echo "Making a throwaway certificate"
mkdir -p "$WORK/tls"
podman run --rm -v "$WORK/tls:/w:z" pq-tls-check-client openssl req -x509 -newkey ec \
    -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=DNS:localhost -keyout /w/key.pem -out /w/cert.pem 2>/dev/null
chmod 644 "$WORK/tls/"*.pem

podman network create --subnet "$SUBNET" "$NET" >/dev/null
podman run -d --name "$CLIENT" --network "$NET" --ip "$CLIENT_IP" \
    -v "$WORK/tls:/tls:ro,z" pq-tls-check-client sleep infinity >/dev/null

# Nginx access-log lines (JSON) seen so far.
log_lines() { podman logs pqtls-check-nginx 2>/dev/null | grep -c '^{' || true; }
# The group Nginx logged for the newest request.
last_curve() {
    podman logs pqtls-check-nginx 2>/dev/null | grep '^{' | tail -1 \
        | sed -n 's/.*"ssl_curve":"\([^"]*\)".*/\1/p'
}

# handshake PORT ARGS... : sends GET /healthz over openssl s_client.
# Prints the client's negotiated group; succeeds only on an HTTP 200.
handshake() {
    local port=$1; shift
    local out
    out=$(printf 'GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n' \
        | podman exec -i "$CLIENT" timeout 10 openssl s_client -connect "$POD_IP:$port" \
            -servername localhost -CAfile /tls/cert.pem -verify_return_error -ign_eof "$@" 2>&1) || true
    printf '%s\n' "$out" > "$WORK/last-handshake.txt"
    grep -q '^HTTP/1.1 200' <<<"$out" || return 1
    sed -n 's/^Negotiated TLS1.3 group: //p; s/^Peer Temp Key: \([^,]*\).*/\1/p' <<<"$out" | head -1
}

# expect_ok NAME EXPECTED_GROUP ARGS...
expect_ok() {
    local name=$1 want=$2; shift 2
    local before client server
    before=$(log_lines)
    if ! client=$(handshake 8443 "$@"); then
        fail "$name: handshake or request failed"
        grep -E 'error|alert|HTTP/|group|Verify return|CONNECTED' "$WORK/last-handshake.txt" | head -8 | sed 's/^/        /'
        return
    fi
    for _ in 1 2 3 4 5; do [ "$(log_lines)" -gt "$before" ] && break; sleep 0.2; done
    server=$(last_curve)
    if [ "$server" = "$want" ]; then
        pass "$name: Nginx logged $server (client saw ${client:-?})"
    else
        fail "$name: Nginx logged '$server', expected $want (client saw ${client:-?})"
    fi
}

# expect_refused NAME PORT ARGS...
expect_refused() {
    local name=$1 port=$2; shift 2
    if handshake "$port" "$@" >/dev/null; then fail "$name: connected, expected a refusal"; else pass "$name: refused"; fi
}

edge_client() {
    podman exec "$CLIENT" curl -fsS --max-time 10 --cacert /tls/cert.pem \
        --resolve "localhost:8443:$POD_IP" "$@" https://localhost:8443/_pytincture/edge-client
}

for mode in $MODES; do
    echo "Mode: $mode"
    cleanup_quiet
    podman pod create --name "$POD" --network "$NET" --ip "$POD_IP" >/dev/null
    podman run -d --pod "$POD" --name pqtls-check-app \
        -e PYTINCTURE_TRUST_PROXY_HEADERS=true \
        -e PYTINCTURE_ALLOWED_HOSTS=localhost \
        -e PYTINCTURE_CANONICAL_ORIGIN=https://localhost:8443 \
        pq-tls-check-app >/dev/null
    podman run -d --pod "$POD" --name pqtls-check-nginx \
        -e PQ_TLS_MODE="$mode" -e PROXY_PROTOCOL=on -e TRUSTED_PROXY_CIDR=127.0.0.1/32 \
        -e SERVER_NAME=localhost \
        -v "$WORK/tls:/run/tls:ro,z" pq-tls-nginx:check >/dev/null
    podman run -d --pod "$POD" --name pqtls-check-haproxy \
        -v "$HERE/check/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro,Z" \
        docker.io/library/haproxy:3.2-alpine@sha256:12f5bd5226e570b7f600a3569406c1a53b000e2359d163d5960b357b92918e82 >/dev/null

    ready=0
    for _ in $(seq 1 60); do
        if edge_client >/dev/null 2>&1; then ready=1; break; fi
        sleep 1
    done
    if [ "$ready" -ne 1 ]; then
        fail "the chain never answered"
        podman logs pqtls-check-app 2>&1 | tail -20
        podman logs pqtls-check-nginx 2>&1 | tail -20
        continue
    fi

    if [ "$mode" = require ]; then
        expect_ok      "hybrid client, TLS 1.3" X25519MLKEM768 -tls1_3 -groups X25519MLKEM768
        expect_ok      "dual client" X25519MLKEM768 -groups X25519MLKEM768:X25519
        expect_refused "classical client" 8443 -groups X25519:secp256r1
        expect_refused "TLS 1.2" 8443 -tls1_2
    else
        expect_ok      "hybrid client, TLS 1.3" X25519MLKEM768 -tls1_3 -groups X25519MLKEM768
        expect_ok      "dual client" X25519MLKEM768 -groups X25519MLKEM768:X25519
        expect_ok      "classical client" X25519 -groups X25519:secp256r1
        # A TLS 1.2 client must offer the ECDSA certificate's curve (P-256) too.
        expect_ok      "TLS 1.2" X25519 -tls1_2 -groups X25519:secp256r1
    fi

    seen=$(edge_client || true)
    [ "$seen" = "{\"client_host\":\"$CLIENT_IP\"}" ] \
        && pass "edge-client sees the real client ($CLIENT_IP)" \
        || fail "edge-client returned '$seen', expected $CLIENT_IP"
    forged=$(edge_client -H 'X-Forwarded-For: 203.0.113.9' || true)
    [ "$forged" = "{\"client_host\":\"$CLIENT_IP\"}" ] \
        && pass "a forged X-Forwarded-For is replaced" \
        || fail "with a forged X-Forwarded-For, edge-client returned '$forged'"
    expect_refused "no proxy protocol header (straight to Nginx)" 443 -groups X25519MLKEM768

    # Production edge: HTTP redirects to the canonical HTTPS URL, and HTTPS sets HSTS.
    location=$(podman exec "$CLIENT" curl -sS --max-time 10 -o /dev/null -w '%{http_code} %{redirect_url}' \
        --resolve "localhost:8080:$POD_IP" http://localhost:8080/healthz || true)
    [ "$location" = "301 https://localhost/healthz" ] \
        && pass "HTTP redirects to https://localhost/healthz" \
        || fail "HTTP answered '$location', expected a 301 to https://localhost/healthz"
    hsts=$(podman exec "$CLIENT" curl -sS --max-time 10 -o /dev/null -D - --cacert /tls/cert.pem \
        --resolve "localhost:8443:$POD_IP" https://localhost:8443/healthz \
        | tr -d '\r' | sed -n 's/^strict-transport-security: //Ip' || true)
    [ "$hsts" = "max-age=31536000" ] \
        && pass "HTTPS sends Strict-Transport-Security: $hsts" \
        || fail "HTTPS sent Strict-Transport-Security '$hsts', expected max-age=31536000"
    podman exec pqtls-check-nginx cat /etc/nginx/conf.d/default.conf > "$WORK/rendered.conf"
    audit=$(python3 - "$ROOT/scripts" "$WORK/rendered.conf" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from audit_production_edge import _nginx_proxy_checks
checks = _nginx_proxy_checks(open(sys.argv[2]).read(), "localhost")
print(" ".join(name for name, ok in checks.items() if not ok) or "ok")
PY
)
    [ "$audit" = ok ] \
        && pass "the edge audit's config checks pass on the rendered config" \
        || fail "the edge audit's config checks failed: $audit"
done

if [ "$FAILED" -ne 0 ]; then echo "check.sh: FAILED"; exit 1; fi
echo "check.sh: all checks passed"
