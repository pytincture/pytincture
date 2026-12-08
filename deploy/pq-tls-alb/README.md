# Hybrid post-quantum TLS on an ALB (`prefer`)

An Application Load Balancer can offer hybrid post-quantum key exchange
(X25519MLKEM768) by switching its HTTPS listener to a `-PQ-` security policy.
Clients that offer the hybrid group use it on TLS 1.3. Every other client
connects as before. That is the `prefer` mode from #431.

An ALB can't `require` hybrid key exchange. AWS doesn't document a policy that
turns classical clients away. For `require`, use the NLB and Nginx recipe in
[`../pq-tls-nginx`](../pq-tls-nginx/README.md).

PyTincture's `PYTINCTURE_TLS_HYBRID` setting doesn't apply here. Behind an ALB,
the listener's policy decides.

## Pick the policy

Find the listener's current policy in the left column and switch to the one
next to it. Each PQ policy allows the same TLS versions as the policy it
replaces, plus TLS 1.3 for policies that predate it, because hybrid key
exchange needs TLS 1.3. For TLS 1.2 and below, each one keeps exactly the old
policy's ciphers, adding none and dropping none, unless the row says
otherwise. So a policy that only allowed forward-secret (ECDHE) ciphers still
does after the switch.

Checked against AWS's [ALB security policy list](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/describe-ssl-policies.html)
on 2026-12-08. AWS adds policies over time, so check the list for anything not
shown here.

| Current policy | Switch to | TLS versions after | Notes |
| --- | --- | --- | --- |
| `ELBSecurityPolicy-TLS13-1-3-2021-06` | `ELBSecurityPolicy-TLS13-1-3-PQ-2025-09` | 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-2021-06` | `ELBSecurityPolicy-TLS13-1-2-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-Res-2021-06` | `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-Ext1-2021-06` | `ELBSecurityPolicy-TLS13-1-2-Ext1-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-Ext2-2021-06` | `ELBSecurityPolicy-TLS13-1-2-Ext2-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-0-2021-06` | `ELBSecurityPolicy-TLS13-1-0-PQ-2025-09` | 1.0 to 1.3 | |
| `ELBSecurityPolicy-2016-08` (the CloudFormation and CLI default) | `ELBSecurityPolicy-TLS13-1-0-PQ-2025-09` | 1.0 to 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-FS-2018-06` | **Operator decision**, see [below](#elbsecuritypolicy-fs-2018-06-needs-a-decision) | | No PQ policy keeps both TLS 1.0 and forward secrecy |
| `ELBSecurityPolicy-TLS-1-2-2017-01` | `ELBSecurityPolicy-TLS13-1-2-Ext1-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-TLS-1-2-Ext-2018-06` | `ELBSecurityPolicy-TLS13-1-2-Ext2-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-FS-1-2-2019-08` | `ELBSecurityPolicy-TLS13-1-2-Ext0-FIPS-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3. A FIPS policy, the only PQ policy with exactly these ciphers. See [the note](#elbsecuritypolicy-fs-1-2-2019-08-maps-to-a-fips-policy) |
| `ELBSecurityPolicy-FS-1-2-Res-2020-10` | `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-FS-1-2-Res-2019-08` | `ELBSecurityPolicy-TLS13-1-2-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-TLS13-1-3-FIPS-2023-04` | `ELBSecurityPolicy-TLS13-1-3-FIPS-PQ-2025-09` | 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-FIPS-2023-04` | `ELBSecurityPolicy-TLS13-1-2-FIPS-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-Res-FIPS-2023-04` | `ELBSecurityPolicy-TLS13-1-2-Res-FIPS-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-Ext0-FIPS-2023-04` | `ELBSecurityPolicy-TLS13-1-2-Ext0-FIPS-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-Ext1-FIPS-2023-04` | `ELBSecurityPolicy-TLS13-1-2-Ext1-FIPS-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-2-Ext2-FIPS-2023-04` | `ELBSecurityPolicy-TLS13-1-2-Ext2-FIPS-PQ-2025-09` | 1.2, 1.3 | |
| `ELBSecurityPolicy-TLS13-1-0-FIPS-2023-04` | `ELBSecurityPolicy-TLS13-1-0-FIPS-PQ-2025-09` | 1.0 to 1.3 | |

These have **no PQ policy with the same TLS versions**. Hybrid key exchange
would mean either dropping TLS 1.1 or adding TLS 1.0, and that's a separate
decision for whoever owns the listener:

- `ELBSecurityPolicy-TLS-1-1-2017-01`, `ELBSecurityPolicy-FS-1-1-2019-08`,
  `ELBSecurityPolicy-TLS13-1-1-2021-06` and
  `ELBSecurityPolicy-TLS13-1-1-FIPS-2023-04` (minimum TLS 1.1).
- The `RFC9151` FIPS policies. AWS's CNSA 2.0 PQ policies
  (`ELBSecurityPolicy-TLS13-1-3-CNSA2-INTEROP1-FIPS-PQ-2026-07` and
  `ELBSecurityPolicy-TLS13-1-2-CNSA2-INTEROP2-FIPS-PQ-2026-07`) are a
  different suite, so they aren't a drop-in swap.

### `ELBSecurityPolicy-FS-2018-06` needs a decision

`FS-2018-06` allows TLS 1.0 to 1.2 with forward-secret (ECDHE) ciphers only.
Every PQ policy that still allows TLS 1.0 and 1.1 also allows RSA key
exchange. So whoever owns the listener has to pick one of these. Neither is a
drop-in:

| Choice | Keeps | Gives up |
| --- | --- | --- |
| `ELBSecurityPolicy-TLS13-1-0-PQ-2025-09` | TLS 1.0 and 1.1 clients, and all 12 current ciphers | Forward secrecy on TLS 1.2 and below. It adds `AES128-GCM-SHA256`, `AES128-SHA256`, `AES128-SHA`, `AES256-GCM-SHA384`, `AES256-SHA256` and `AES256-SHA`, which use RSA key exchange. A client that picks one of these has its traffic exposed if the certificate's private key leaks later. |
| `ELBSecurityPolicy-TLS13-1-2-Ext0-FIPS-PQ-2025-09` | Forward secrecy, and all 12 current ciphers | TLS 1.0 and 1.1: clients that can't do TLS 1.2 can no longer connect. The FIPS notes below also apply. |

Before choosing, check the ALB access logs (`ssl_protocol` field) for TLS 1.0
and 1.1 connections. If there are none, the second row costs nothing.

### `ELBSecurityPolicy-FS-1-2-2019-08` maps to a FIPS policy

`TLS13-1-2-Ext0-FIPS-PQ-2025-09` is the only PQ policy whose TLS 1.2 ciphers
are exactly the 12 ECDHE ciphers of `FS-1-2-2019-08`. Being a FIPS policy, it
changes TLS 1.3 only, which this listener didn't have before:

- No `TLS_CHACHA20_POLY1305_SHA256`.
- No classical `x25519` group. A TLS 1.3 client without hybrid support gets
  `secp256r1` instead.

TLS 1.2 clients see no change. If you'd rather stay out of the FIPS family,
`ELBSecurityPolicy-TLS13-1-2-PQ-2025-09` also allows forward-secret ciphers
only. It drops the four SHA-1 CBC ciphers (`ECDHE-ECDSA-AES128-SHA`,
`ECDHE-RSA-AES128-SHA`, `ECDHE-ECDSA-AES256-SHA`, `ECDHE-RSA-AES256-SHA`), so
check the access logs for those first.

Don't use `Ext1-PQ` or `Ext2-PQ` for an `FS-` policy: both add RSA
key-exchange ciphers.

## Switch

Read the listener's current policy, and keep a note of it for the rollback:

```bash
aws elbv2 describe-listeners --load-balancer-arn "$ALB_ARN" \
  --query 'Listeners[?Protocol==`HTTPS`].[ListenerArn,SslPolicy]' --output table
```

Switch to the policy from the table:

```bash
aws elbv2 modify-listener --listener-arn "$LISTENER_ARN" \
  --ssl-policy ELBSecurityPolicy-TLS13-1-2-PQ-2025-09
```

In CloudFormation, set `SslPolicy` on the `AWS::ElasticLoadBalancingV2::Listener`
instead. A listener without `SslPolicy` uses `ELBSecurityPolicy-2016-08`.

## Verify

```bash
# Hybrid: expect "Negotiated TLS1.3 group: X25519MLKEM768"
openssl s_client -connect service.example.com:443 -servername service.example.com \
  -tls1_3 -groups X25519MLKEM768 </dev/null 2>&1 | grep -E 'group|Verify return'

# Classical clients still connect: expect "Negotiated TLS1.3 group: X25519"
# (secp256r1 on a FIPS policy, which has no classical x25519)
openssl s_client -connect service.example.com:443 -servername service.example.com \
  -groups X25519:secp256r1 </dev/null 2>&1 | grep -E 'group|Verify return'
```

These need OpenSSL 3.5 or later on the machine running them. ALB access logs
record the TLS protocol and cipher but not the key exchange group, so the
check comes from the client side. Then sign in, make one BFF call and load the
app in a current Chrome or Firefox, which offer X25519MLKEM768 by default.

## Roll back

Run the same command with the policy you noted:

```bash
aws elbv2 modify-listener --listener-arn "$LISTENER_ARN" --ssl-policy "$PREVIOUS_POLICY"
```

Then rerun the classical check above. It should connect as it did before the switch.
