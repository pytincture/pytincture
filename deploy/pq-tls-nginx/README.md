# Hybrid post-quantum TLS with an NLB and Nginx (`require` or `prefer`)

This recipe puts Nginx, linked against OpenSSL 3.5 or later, in front of
PyTincture in the same ECS task, behind a Network Load Balancer in TCP mode.
Nginx terminates TLS and enforces the mode:

| `PQ_TLS_MODE` | TLS versions | Groups | Result |
| --- | --- | --- | --- |
| `require` (default) | 1.3 | `X25519MLKEM768` | Only clients that offer hybrid key exchange connect. Others fail the handshake, before login. |
| `prefer` | 1.2, 1.3 | `X25519MLKEM768:X25519:secp256r1` | Hybrid when the client offers it, classical otherwise. |

For `prefer` on an ALB, switch the listener's policy instead; see
[`../pq-tls-alb`](../pq-tls-alb/README.md). PyTincture's `PYTINCTURE_TLS_HYBRID`
setting is for PyTincture's own HTTPS listener and doesn't apply behind a proxy.

## Files

- `Containerfile`: the official `nginx` Alpine image, pinned by digest. The
  build fails if Nginx's OpenSSL is older than 3.5.
- `nginx/`: `nginx.conf` (JSON access log) and the server template. The
  template holds an HTTPS server with the `location` block from the
  [reverse proxy guide](../../docs/production-deployment.md#reverse-proxy),
  written out inline so the edge audit can read it, and an HTTP server that
  only redirects.
- `entrypoint.d/05-pq-tls.envsh`: checks the settings and writes the
  certificate before Nginx starts. Bad settings stop the container with a
  message.
- `template.yaml` and `pq-tls.guard`: the NLB, ECS service and task, and the
  rules that keep their pairing intact.
- `check.sh` and `check/`: the local handshake check.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `SERVER_NAME` | (none) | Required. The public host name, e.g. `service.example.com`. It is used for `server_name` and for HTTP's redirect target. The template takes it from `CanonicalOrigin`. |
| `PQ_TLS_MODE` | `require` | `require` or `prefer` |
| `PROXY_PROTOCOL` | `on` | `on` behind the NLB; `off` when clients connect straight to Nginx |
| `TRUSTED_PROXY_CIDR` | (none) | Required when `PROXY_PROTOCOL=on`. Comma-separated CIDRs that may send proxy protocol headers. The template passes the VPC's CIDR. |
| `UPSTREAM` | `127.0.0.1:8070` | Where PyTincture listens inside the task |
| `TLS_CERT_PEM`, `TLS_KEY_PEM` | (none) | The certificate chain and key. Without them, mount `/run/tls/cert.pem` and `/run/tls/key.pem`. |
| `HSTS_HEADER` | `max-age=31536000` | The `Strict-Transport-Security` value. Add `; includeSubDomains` or `; preload` only if the whole domain is ready for it. |

PyTincture must serve plain HTTP on `127.0.0.1:8070` with
`PYTINCTURE_TRUST_PROXY_HEADERS=true`, `PYTINCTURE_ALLOWED_HOSTS` and
`PYTINCTURE_CANONICAL_ORIGIN` set, as the template does. Uvicorn's default
`--forwarded-allow-ips` (127.0.0.1) then trusts Nginx's `X-Forwarded-For` and
nothing else.

## Proxy protocol must match on both sides

The NLB sends the client's address in a proxy protocol v2 header, because an
NLB with `ip` targets doesn't keep it otherwise. Nginx reads that header
(`real_ip_header proxy_protocol`), and only from `TRUSTED_PROXY_CIDR`, so
`$remote_addr` and the `X-Forwarded-For` it sends are the real client.

The target group's `proxy_protocol_v2.enabled` and Nginx's `PROXY_PROTOCOL`
must agree. If they don't, every connection fails, health checks included.
The Guard rules check the template's side. Health checks are plain TCP,
because ELB's TLS health checks can't negotiate a hybrid-only group. Inside
the task, a container health check on `/readyz` covers PyTincture.

## Certificates

With TCP pass-through, the certificate lives in Nginx, not in ACM on the load
balancer. Store the PEM chain and key as two Secrets Manager secrets and pass
their ARNs to the template. The entrypoint writes them to `/run/tls` (mode
0600) and removes them from Nginx's environment.

Nginx reads the certificate when it starts. After renewing it, update the
secrets and start new tasks:

```bash
aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --force-new-deployment
```

With an ECDSA P-256 certificate, TLS 1.2 clients must offer `secp256r1`. Real
browsers and libraries always do.

## Deploy

1. Build the image and push it to your registry, then pin it by digest:
   `podman build -t "$REGISTRY/pq-tls-nginx" deploy/pq-tls-nginx`.
2. Create the two secrets.
3. Deploy `template.yaml` with your VPC, subnets, both images, the secret
   ARNs, `PqTlsMode`, `CanonicalOrigin` and `AllowedHosts`.
4. Point the service's DNS name at the `LoadBalancerDnsName` output.

Check template changes offline with `python scripts/validate_pq_tls_template.py`,
after installing `cfn-lint==1.46.0` and `guardpycfn==0.1.0`. CI runs it from
`.github/workflows/pq-tls-proxy.yml`.

## Verify

```bash
# Hybrid: expect "Negotiated TLS1.3 group: X25519MLKEM768"
openssl s_client -connect service.example.com:443 -servername service.example.com \
  -tls1_3 -groups X25519MLKEM768 </dev/null 2>&1 | grep -E 'group|Verify return'

# Under require, classical clients fail the handshake; under prefer they connect
openssl s_client -connect service.example.com:443 -servername service.example.com \
  -groups X25519:secp256r1 </dev/null 2>&1 | grep -E 'group|alert|Verify return'
```

The client needs OpenSSL 3.5 or later. On the server side, Nginx's access log
has one JSON line per request. Its `ssl_curve` field shows the group that was
negotiated, and `remote_addr` should be the client, not the NLB:

```json
{"remote_addr":"203.0.113.7","ssl_protocol":"TLSv1.3","ssl_curve":"X25519MLKEM768","uri":"/healthz","status":200}
```

`nginx -V` shows the OpenSSL that Nginx was built with, not necessarily the
one it loads, so the handshake is the real check.

## Production edge audit

This Nginx is the TLS-terminating edge, so it covers what
`scripts/audit_production_edge.py` checks at the edge:

- **HTTP:** port 80 (a second NLB listener) only answers with a `301` to
  `https://SERVER_NAME` plus the same path.
- **HSTS:** HTTPS responses carry `Strict-Transport-Security: HSTS_HEADER`.
  The default, one year, is the audit's minimum.
- **Forwarded headers:** the HTTPS server for `SERVER_NAME` replaces `Host`,
  `X-Forwarded-Host`, `X-Forwarded-Proto` and `X-Forwarded-For` in the
  `location` block itself.

Pass the config Nginx actually rendered to the audit:

```bash
docker exec <nginx container> cat /etc/nginx/conf.d/default.conf > edge.conf
python scripts/audit_production_edge.py --proxy-config edge.conf ...
```

`check.sh` runs the audit's config checks on that file and checks the redirect
and HSTS header live. It doesn't run the full audit, which also needs a public
hostname and a canonical probe route.

## Local check

```bash
deploy/pq-tls-nginx/check.sh all    # or: require, prefer
```

It needs Podman, uv and `python3`. It builds this image, a PyTincture wheel
from the checkout and a client image. HAProxy stands in for the NLB on both
ports, sending proxy protocol v2 headers. For each mode the script:

- makes real handshakes and reads the negotiated group from Nginx's log
- checks that PyTincture sees the real client address, including when the
  request carries a forged `X-Forwarded-For`
- checks the HTTP redirect and the HSTS header
- runs the edge audit's config checks on the config Nginx rendered

It removes what it created when it finishes.

## Roll back

Switch `PqTlsMode` from `require` to `prefer` and update the stack, so
classical clients connect again. Then confirm with the classical check above.
