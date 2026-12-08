# Hybrid post-quantum TLS behind a proxy (#433)

Status: approved 2026-12-08 (S-6 added and approved the same day)

Deployments that terminate TLS in front of PyTincture get a tested way to turn on
hybrid post-quantum key exchange (X25519MLKEM768). An ALB can `prefer` it by
switching the listener to a `-PQ-` security policy. To `require` it, traffic goes
through an NLB in TCP mode to an Nginx container, linked against OpenSSL 3.5 or
later, in the same ECS task as PyTincture. This is the proxy half of #431. #432
(PR #446) covers PyTincture's own listener.

## Today

- `docs/production-deployment.md:217` ("Reverse proxy") has an example Nginx
  `location` block: `X-Forwarded-For $remote_addr`, `Host` /
  `X-Forwarded-Host` / `X-Forwarded-Proto` replaced, `proxy_buffering off`,
  `proxy_read_timeout 310s`. `scripts/audit_production_edge.py` checks deployed
  Nginx configs against those rules, and `/_pytincture/edge-client`
  (`pytincture/backend/app.py:630`) reports the peer the app sees.
- `deploy/lambda-web-adapter/` is the only deploy example. It sets the pattern
  for this plan: a CloudFormation `template.yaml`, Guard rules, a validator in
  `scripts/validate_lambda_template.py`, and its own workflow,
  `.github/workflows/lambda-streaming.yml`, which runs `cfn-lint==1.46.0` and
  `guardpycfn==0.1.0` without cloud credentials.
- `deploy/` isn't part of the sdist or wheel (`MANIFEST.in`,
  `pyproject.toml` packages `pytincture*`), so the release allowlist in
  `contracts/release-artifacts-v1.json` doesn't change.
- No hybrid TLS anywhere on `main` yet. #446 adds `PYTINCTURE_TLS_HYBRID`,
  but that setting is for PyTincture's own listener and doesn't apply behind a
  proxy. This plan doesn't touch PyTincture's code.
- The official `nginx:alpine` image (Nginx 1.31.10, Alpine 3.24) is built with
  and runs OpenSSL 3.5.9. `nginx:latest` (Debian trixie) was built with 3.5.7 and
  runs 3.5.9. Both checked locally on 2026-12-08.

Facts from AWS's documentation (read 2026-12-08):
- PQ ALB policies: `ELBSecurityPolicy-TLS13-1-3-PQ-2025-09`, `-TLS13-1-2-PQ-`,
  `-TLS13-1-2-Res-PQ-`, `-TLS13-1-2-Ext1-PQ-`, `-TLS13-1-2-Ext2-PQ-` and
  `-TLS13-1-0-PQ-2025-09`. Each has the same ciphers and TLS versions as the
  `-2021-06` policy of the same name. FIPS and CNSA 2.0 PQ variants exist too;
  S-4 checks their names. Hybrid key exchange happens on TLS 1.3 only.
- The CloudFormation and CLI default, `ELBSecurityPolicy-2016-08`, and the
  other policies that predate TLS 1.3, have no PQ counterpart.
- An NLB TCP target group with target type `ip` doesn't preserve the client IP
  by default. Proxy protocol v2 (`proxy_protocol_v2.enabled`) works with TCP
  listeners, and health check connections carry the header too.
- TCP target groups allow TCP, HTTP and HTTPS health checks. A health check can
  use a port other than the traffic port.

## Decisions

- **D-1: Nginx comes from the official `nginx` Alpine image, pinned by digest.**
  It already links OpenSSL 3.5.9. Its `/etc/nginx/templates` envsubst step
  fills in the per-deployment values, so the image needs no custom build of
  Nginx or OpenSSL. A `RUN` step in the Containerfile fails the build if
  `nginx -V` reports OpenSSL older than 3.5. Cost if wrong: a later image could
  drop to an older OpenSSL, but the build check and S-2's handshake check
  would catch it. (Claude)
- **D-2: The NLB passes the client address with proxy protocol v2, not client
  IP preservation.** Preservation is off by default for `ip` targets, and it
  breaks hairpin connections. Proxy protocol works with any target. Nginx
  listens with `proxy_protocol` and uses `real_ip_header proxy_protocol`, with
  `set_real_ip_from` set to the VPC CIDR. `$remote_addr` is then the real
  client, so the forwarded headers stay exactly as `production-deployment.md`
  and the edge audit expect. Cost if wrong: if the target group's attribute and
  Nginx don't match, every connection fails, including health checks, so it
  shows up immediately (likely failure 1). (Claude)
- **D-3: One image with two modes, chosen by `PQ_TLS_MODE=require|prefer`
  (default `require`).**
  - `require`: `ssl_protocols TLSv1.3;` and `ssl_ecdh_curve X25519MLKEM768;`.
  - `prefer`: `ssl_protocols TLSv1.2 TLSv1.3;` and
    `ssl_ecdh_curve X25519MLKEM768:X25519:secp256r1;`, as #433 specifies.
  - Any other value stops the container at start, naming the allowed values.
  - `PROXY_PROTOCOL=on|off` (default `on`). `off` is for hosts with no NLB in
    front, such as #434's Linode run.
  
  Cost if wrong: small, since these are two lines in a template. (Claude)
- **D-4: The certificate and key come from Secrets Manager in ECS, and from
  mounted files locally.** NLB TCP pass-through means the certificate lives in
  Nginx, and ACM can't hand it to a container. The task definition injects
  `TLS_CERT_PEM` and `TLS_KEY_PEM` as ECS `secrets`. The entrypoint writes them
  to `/run/tls/` with mode 0600 before Nginx starts. If neither variable is
  set, the files are expected to be mounted at `/run/tls/cert.pem` and
  `/run/tls/key.pem`. Either way, starting with no certificate fails with a
  clear message. Cost if wrong: renewal is manual, either updating the secret
  and redeploying or using exportable ACM certificates. The README says so.
  (Claude)
- **D-5: Health checks are TCP on 443.** ELB's TLS health checks can't
  negotiate a hybrid-only group (#433). An HTTP check would need a second
  listener without TLS, which only adds surface. A TCP check proves Nginx
  accepts connections. ECS's container health check, `wget` to
  `http://127.0.0.1:8070/readyz` inside the task, covers PyTincture itself.
  Cost if wrong: an unready PyTincture behind a live Nginx stays in service
  until ECS replaces the task. (Claude)
- **D-6: Tasks run on Fargate, with PyTincture listening only on
  `127.0.0.1:8070`.** In awsvpc mode the containers share localhost, so
  PyTincture is never exposed. It runs with `PYTINCTURE_TRUST_PROXY_HEADERS=true`
  and trusts only 127.0.0.1. The NLB gets a security group, and the task's
  security group allows 443 only from that group. Cost if wrong: an EC2
  launch type needs other networking, which is out of scope. (Claude)
- **D-7: How ALB policies map to PQ policies.**
  - Each `-2021-06` TLS 1.3 policy maps to its `-PQ-2025-09` namesake, with the
    same TLS versions and ciphers.
  - Policies that predate TLS 1.3 map to the PQ policy with the same minimum
    TLS version. `2016-08`, `2015-05` and `TLS-1-0-*` go to
    `TLS13-1-0-PQ-2025-09`, and `TLS-1-2-*` goes to `TLS13-1-2-Ext1-PQ-2025-09`.
    This adds TLS 1.3, which PQ needs, and can change the cipher list, so the
    table marks these rows "check ciphers".
  - A minimum of TLS 1.1 (`TLS-1-1-2017-01`, `TLS13-1-1-2021-06`) has no PQ
    policy with the same versions, so the table says so rather than quietly
    widening to 1.0 or narrowing to 1.2.
  
  Cost if wrong: an operator could switch to a policy that drops a cipher an
  old client uses. Rollback is a single policy-name change. (Claude)
- **D-8: The AWS part is checked offline, like the Lambda recipe.** A new
  `scripts/validate_pq_tls_template.py` runs `cfn-lint` and Guard rules from a
  new workflow, `.github/workflows/pq-tls-proxy.yml`. The same workflow runs
  S-2's Podman check on Ubuntu with Docker. Deploying to AWS is out of scope
  for CI (#433), and the real NLB and ALB checks belong to #434, in the team's
  account. (Claude)

## Open questions

None block building. Two questions for Stephen, to raise on the PR:
- **Q-1:** is CloudFormation the format the team wants, rather than Terraform
  or CDK? The Lambda recipe's precedent is CloudFormation (D-8).
- **Q-2:** S-6 (D-13) is a proposal: Nginx also handles the HTTP redirect,
  HSTS and `server_name`, so the recipe passes the production edge audit on
  its own. Does he want that, or the edge left at 443 only, with the redirect
  and HSTS handled elsewhere?

## Steps

### [x] S-1: Nginx image and configs for both modes
- Files: `deploy/pq-tls-nginx/Containerfile`, `nginx/templates/default.conf.template`
  and `entrypoint.d/05-pq-tls.envsh`. The `location` block copied from
  `production-deployment.md:221` started out as `nginx/proxy.inc` and moved
  inline in S-6.
- Interfaces:
  - Environment: `PQ_TLS_MODE` (`require` | `prefer`, default `require`),
    `PROXY_PROTOCOL` (`on` | `off`, default `on`), `TRUSTED_PROXY_CIDR`
    (required when proxy protocol is on), `UPSTREAM` (default `127.0.0.1:8070`),
    `TLS_CERT_PEM` and `TLS_KEY_PEM` (optional, D-4).
  - The image listens on 443.
- Values:
  - The access log is one JSON line per request with `ssl_protocol`,
    `ssl_curve`, `remote_addr`, `status` and `request_uri` (the path only, with
    no query string, since callbacks can carry OAuth or SAML material).
  - `ssl_session_tickets` is left on (#431 decision 4), and nothing sets
    `AllowNoDHEKEX`.
- Check:
  - `podman build` succeeds, and its `RUN` check prints OpenSSL ≥ 3.5.
  - `nginx -t` passes in both modes, with proxy protocol on and off.
  - `PQ_TLS_MODE=bogus` exits non-zero and names the allowed values.
  - Starting with no certificate exits non-zero with the D-4 message.
- Needs: nothing.
- Done 2026-12-08: `nginx:1.31.10-alpine` (index digest `7fc0fb4a…`), and the
  build check printed "OpenSSL built 3.5, installed 3.5". With the threshold
  forced to 3.99 the build fails. `nginx -t` passes for require and prefer,
  each with proxy protocol on and off. These exit 1 with their messages: a
  bogus mode, proxy protocol without `TRUSTED_PROXY_CIDR`, a malformed CIDR,
  no certificate, and only one secret. Secret files are mode 600, and
  `TLS_KEY_PEM` isn't in Nginx's environment (`/proc/1/environ`).

### [x] S-2: Local handshake check
- Files: `deploy/pq-tls-nginx/check.sh` and `deploy/pq-tls-nginx/haproxy.cfg`.
- Interfaces:
  - `check.sh [require|prefer|all]` runs one Podman pod per mode, with three
    containers:
    - PyTincture: `tests/e2e_server.py` or the quickstart, bound to
      `127.0.0.1:8070`.
    - The S-1 image, with a throwaway self-signed certificate made by `openssl`.
    - HAProxy, pinned by digest, in TCP mode with `send-proxy-v2`. It stands in
      for the NLB.
  - It exits non-zero on the first failed check, and removes its pods and
    certificate on exit.
- Check: each line below passes, and Nginx's log shows the group.
  - `require`:
    - `openssl s_client -tls1_3 -groups X25519MLKEM768` succeeds, and the log
      shows `ssl_curve=X25519MLKEM768`.
    - `-groups X25519:secp256r1` fails.
    - `-tls1_2` fails.
  - `prefer`:
    - `-groups X25519MLKEM768:X25519` negotiates X25519MLKEM768, according to
      the log.
    - `-groups X25519` connects.
    - `-tls1_2` connects.
  - Both modes:
    - `/_pytincture/edge-client` reports the address HAProxy saw, not HAProxy's
      own. With a forged `X-Forwarded-For: 203.0.113.9` it still does.
    - `/healthz` returns 200 through the chain.
    - A connection with no proxy protocol header is refused while
      `PROXY_PROTOCOL=on`.
- Needs: S-1.
- Done 2026-12-08: `deploy/pq-tls-nginx/check.sh all` → all 14 checks passed
  (7 per mode), about 20 s once the images are cached. With `require`
  weakened to classical groups, "classical client" fails as it should.
  Nothing is left behind afterwards (no pods, containers or networks).

### [x] S-3: NLB + ECS template and offline validation
- Files: `deploy/pq-tls-nginx/template.yaml`, `deploy/pq-tls-nginx/pq-tls.guard`,
  `scripts/validate_pq_tls_template.py`, `tests/test_pq_tls_template.py`, and
  `.github/workflows/pq-tls-proxy.yml`.
- Interfaces (template parameters): `VpcId`, `VpcCidr`, `PublicSubnetIds`,
  `PrivateSubnetIds`, `NginxImage`, `PytinctureImage`, `TlsCertSecretArn`,
  `TlsKeySecretArn`, `PqTlsMode` (`require` | `prefer`), `DesiredCount`
  (default 2).
- Values:
  - An internet-facing NLB with a security group, and a TCP listener on 443.
  - A TCP target group with target type `ip`, `proxy_protocol_v2.enabled=true`,
    and a TCP health check on the traffic port.
  - A Fargate service. The task has `nginx` (essential, port 443) and
    `pytincture` (essential, no port mappings, `/readyz` container health
    check).
  - The task's security group allows 443 only from the NLB's security group.
  - A log group with 7 days' retention, as the Lambda template has.
- Check:
  - `python scripts/validate_pq_tls_template.py` prints PASS for cfn-lint and
    for Guard.
  - `pytest tests/test_pq_tls_template.py` passes. It mutates the template and
    expects Guard to fail when any of these is true:
    - the listener is TLS rather than TCP
    - proxy protocol is off
    - the health check is HTTPS
    - PyTincture publishes a port
    - 443 is open to `0.0.0.0/0` on the task
  - The new workflow runs S-2 and these checks, and passes on the PR.
- Needs: S-1 (the image and environment names). S-2 only needs to be done for
  the workflow.
- Local checks 2026-12-08: the validator prints PASS for both. `pytest
  tests/test_pq_tls_template.py` gives 7 passed, and each mutation fails its
  own rule. The full suite gives 1543 passed.
- Done 2026-12-08: the `pq-tls-proxy` workflow passed on PR #448 (1m36s),
  along with every other check on that PR.

### [x] S-4: ALB `prefer` mapping, switch-over and rollback
- Files: `deploy/pq-tls-alb/README.md`.
- Values:
  - The D-7 table, with each row's TLS versions.
  - The commands:
    - Read the current policy: `aws elbv2 describe-listeners` and
      `--query 'Listeners[].SslPolicy'`.
    - Switch: `aws elbv2 modify-listener --ssl-policy <PQ name>`.
    - Roll back: the same command with the old name.
    - The CloudFormation equivalent: `SslPolicy` on
      `AWS::ElasticLoadBalancingV2::Listener`.
  - A verification line using `openssl s_client -groups X25519MLKEM768`.
    #435 writes the full runbook.
- Check:
  - Re-read AWS's ALB security policy page on the day of building, including the
    FIPS and CNSA sections, and confirm that every name in the table appears
    there. Record the date in the README.
  - The real ALB check is #434's.
- Needs: nothing.
- Done 2026-12-08: AWS's policy page was read in full, including the FIPS,
  RFC 9151 and CNSA 2.0 tables and the cipher tables. Every name in
  `deploy/pq-tls-alb/README.md` comes from it. For each legacy row, the
  ciphers it would drop were compared, and only `FS-1-2-Res-2019-08` drops
  any; that row lists them.

### [x] S-5: Link it in
- Files: `deploy/pq-tls-nginx/README.md`, `docs/production-deployment.md`
  (one paragraph under "Reverse proxy" linking both READMEs), and
  `CHANGELOG.md`.
- Values:
  - The README covers the environment variables, the proxy protocol pairing
    (D-2), certificate handling and renewal (D-4), and what the edge audit
    expects.
  - It says that `PYTINCTURE_TLS_HYBRID` doesn't apply behind a proxy.
- Check: the links resolve (`grep` each relative path, and the files exist),
  and the full test suite still passes.
- Needs: S-1 to S-4.
- Done 2026-12-08: every relative link in the three files resolves, and the
  full suite gives 1544 passed.

### [x] S-6: Pass the production edge audit (proposal for Stephen, D-13)
- Files: the S-1 template and entrypoint, `template.yaml`, `pq-tls.guard`,
  `tests/test_pq_tls_template.py`, `check.sh` and `check/haproxy.cfg`.
- Interfaces:
  - New settings: `SERVER_NAME` (required; the template takes it from
    `CanonicalOrigin`'s host) and `HSTS_HEADER` (default `max-age=31536000`).
    The image listens on 80 and 443.
  - The template adds `HttpListener` and `HttpTargetGroup` (TCP 80, proxy
    protocol, TCP health check), and opens 80 in both security groups.
- Values:
  - Port 80 only answers `301 https://SERVER_NAME$request_uri`.
  - The `location` block is inline in the HTTPS server, because
    `audit_production_edge.py` parses one file and follows no `include`.
- Check:
  - `check.sh all` runs 20 checks (10 per mode), 6 times in a row, all
    passing. The checks include the redirect, the HSTS header, and the audit's
    `_nginx_proxy_checks` on the rendered config.
  - The validator and `pytest tests/test_pq_tls_template.py` give 8 passed. A
    mutation of a single resource fails its own rule.
  - A bad `SERVER_NAME` or `HSTS_HEADER` stops the container with a message.
- Needs: S-1 to S-3.
- Done 2026-12-08: as above, and the full suite gives 1544 passed.

## Likely failures

1. Proxy protocol is on in Nginx but off on the target group, or the other way
   round → every connection fails, health checks included, so the target
   never turns healthy → S-2 checks that a header-less connection is refused,
   and S-3's Guard rule pins `proxy_protocol_v2.enabled=true`. The README
   names the pairing.
2. The runtime OpenSSL is older than the one Nginx was built with, or lacks
   ML-KEM → `nginx -t` passes, but hybrid handshakes fail → S-1's build-time
   version check, plus S-2's real handshake (which `nginx -V` can't replace).
3. `set_real_ip_from` doesn't cover the NLB's addresses → the PROXY header is
   ignored, `$remote_addr` is the NLB's private IP, and rate limits and logs
   lump every client together → S-2's edge-client check, with the template
   passing `VpcCidr` through as `TRUSTED_PROXY_CIDR`.
4. A legacy ALB policy is mapped to a PQ policy that drops a cipher a client
   needs → that client can't connect after the switch → the D-7 rows say
   "check ciphers", and S-4's rollback is one command.
5. The certificate secret is rotated but the tasks keep the old one in
   `/run/tls` → the certificate expires in production → the S-5 README states
   that rotation needs a new deployment (`aws ecs update-service
   --force-new-deployment`).

## Not doing

- PyTincture's own listener (#432, PR #446), the full test matrix and the
  Linode and AWS runs (#434), and the runbook (#435).
- Terraform or CDK versions of the template.
- EC2 launch type, Nginx in its own task or service, and egress or outbound TLS.
- Automatic certificate renewal inside the container.

## Decided while building

- **D-9: The settings are checked in `/docker-entrypoint.d/05-pq-tls.envsh`,
  and the official entrypoint's template step renders the config.** Nginx's
  own `nginx.conf` is replaced so that the access log is only the JSON format,
  with no second stock log line. Cost if wrong: none; it's how the official
  image is meant to be extended.
- **D-10: The check's PyTincture installs dependencies from `uv.lock`**
  (`uv export --frozen --no-dev`, `pip --require-hashes`), then the wheel
  built from the checkout. It runs a minimal `create_app()` service on
  `127.0.0.1:8070`, so Uvicorn's default `forwarded_allow_ips` (127.0.0.1)
  trusts Nginx alone. The client runs in its own container at a fixed address
  (10.89.77.20), so the edge-client check knows the right answer. Cost if
  wrong: none for production; it's test scaffolding.
- **D-11: The TLS 1.2 check offers `X25519:secp256r1`, not `X25519` alone.**
  With an ECDSA P-256 certificate, TLS 1.2 needs the certificate's curve among
  the client's groups, and real classical clients always offer it. An
  X25519-only TLS 1.2 client gets `handshake_failure`. Cost if wrong: none for
  real clients. The README notes it for anyone using an ECDSA certificate.
- **D-12: Refines D-7. A legacy policy maps to the PQ policy with the same
  minimum TLS version that drops none of its ciphers, according to AWS's
  cipher tables.**
  - TLS 1.2-only legacy policies (`TLS-1-2-2017-01`, `TLS-1-2-Ext-2018-06`,
    `FS-1-2-2019-08`) go to `TLS13-1-2-Ext2-PQ`, not Ext1. Ext1 would drop six
    CBC ciphers from `TLS-1-2-Ext-2018-06`, and Ext2's ciphers include every
    other TLS13-1-2 PQ variant's.
  - `FS-1-2-Res-*` go to `TLS13-1-2-Res-PQ`. The 2019-08 row lists the four
    ciphers it drops.
  - `2015-05` and `TLS-1-0-2015-04` aren't on AWS's list any more, so they
    aren't in the table.
  - FIPS policies map to their FIPS-PQ namesakes. TLS 1.1 minimums, RFC 9151
    and CNSA policies have no drop-in PQ policy.
  
  Cost if wrong: the same as D-7, and rollback is one command.
- **D-13: Nginx also covers the production edge audit (S-6), as a proposal
  for Stephen (Q-2).** Without it, `scripts/audit_production_edge.py` fails
  this recipe, for three reasons: no `server_name`, the `location` block in an
  `include`, and no HTTP redirect or HSTS at the TLS edge. The user chose to
  add it and put it to Stephen. Cost if wrong: a second listener and two
  settings that a team that handles HTTP elsewhere could take out. (user)
- **D-14: check.sh runs the audit's config checks, not the whole audit.** The
  full audit needs a public hostname and a canonical probe route that the
  minimal check app doesn't have. The redirect and HSTS are checked live
  instead. Cost if wrong: the audit's other checks first run at deployment,
  as they do for any edge.
- **D-15: check.sh waits for readiness with `curl --fail`.** Without it, a 502
  from Nginx counted as ready while PyTincture was still starting, and the
  first handshake check failed now and then (seen once in about eight runs,
  with "HTTP/1.1 502"). Cost if wrong: none.
- **D-16: Refines D-12 after Stephen's review on #448. A replacement must not
  add ciphers either, so forward-secret policies stay forward-secret.**
  - D-12 only checked that a replacement dropped none of the old policy's
    ciphers. It mapped `FS-2018-06` to `TLS13-1-0-PQ` and `FS-1-2-2019-08` to
    `TLS13-1-2-Ext2-PQ`, and both add RSA key-exchange ciphers.
  - Rechecked every row against AWS's cipher tables on 2026-12-08, for both
    dropped and added TLS 1.2-and-below ciphers:
    - `FS-1-2-2019-08` → `TLS13-1-2-Ext0-FIPS-PQ`, the only exact match. The
      README notes what the FIPS policy changes on TLS 1.3, and the non-FIPS
      `TLS13-1-2-PQ` as the alternative, which drops four SHA-1 CBC ciphers.
    - `FS-2018-06` has no PQ policy with TLS 1.0 and forward secrecy only. It's
      marked as an operator decision, with the tradeoff spelled out.
    - `FS-1-2-Res-2019-08` → `TLS13-1-2-PQ`, an exact match, instead of `Res-PQ`,
      which dropped four ciphers.
    - `TLS-1-2-2017-01` → `TLS13-1-2-Ext1-PQ`, an exact match, instead of
      `Ext2-PQ`, which added six.
  - Every other row was already exact.
  - Cost if wrong: one row's advice. Rollback is still one command.
