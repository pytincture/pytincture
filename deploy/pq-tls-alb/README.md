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
replaces, and keeps all of its ciphers unless the row says otherwise. Policies
that predate TLS 1.3 gain TLS 1.3, which hybrid key exchange needs.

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
| `ELBSecurityPolicy-FS-2018-06` | `ELBSecurityPolicy-TLS13-1-0-PQ-2025-09` | 1.0 to 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-TLS-1-2-2017-01` | `ELBSecurityPolicy-TLS13-1-2-Ext2-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-TLS-1-2-Ext-2018-06` | `ELBSecurityPolicy-TLS13-1-2-Ext2-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-FS-1-2-2019-08` | `ELBSecurityPolicy-TLS13-1-2-Ext2-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-FS-1-2-Res-2020-10` | `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3 |
| `ELBSecurityPolicy-FS-1-2-Res-2019-08` | `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09` | 1.2, 1.3 | Adds TLS 1.3. **Drops** `ECDHE-ECDSA-AES128-SHA256`, `ECDHE-RSA-AES128-SHA256`, `ECDHE-ECDSA-AES256-SHA384`, `ECDHE-RSA-AES256-SHA384` |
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
