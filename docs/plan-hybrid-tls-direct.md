# Hybrid post-quantum TLS on PyTincture's own listener (#432)

Status: approved 2026-12-07

When PyTincture serves HTTPS itself, an operator can ask for the hybrid
post-quantum key exchange `X25519MLKEM768`, with
`PYTINCTURE_TLS_HYBRID=prefer` (use it when the client supports it) or
`require` (refuse clients that don't). Unset changes nothing. The same code is
public as `pytincture.tls.uvicorn_tls_options(...)`, so apps that run
`uvicorn.run(create_app(...))` themselves can opt in too. This is #432, part of
#431, with the decisions taken there on 2026-12-07. The proxy path (#433), the test
matrix (#434) and the runbook (#435) are separate.

## Today
- `pytincture/__init__.py`: `launch_service(..., ssl_keyfile=None,
  ssl_certfile=None, ...)` validates `PytinctureConfig.from_env()`, then starts
  `main()` in a child process. `main()` calls
  `uvicorn.run(create_app(config), ssl_keyfile=..., ssl_certfile=..., ...)`.
  Nothing else in PyTincture builds a server `SSLContext`.
- Uvicorn added `Config(ssl_context_factory=...)` in **0.47.0** (checked against
  the wheels on PyPI: 0.46.0 doesn't have it). `pyproject.toml` allows
  `uvicorn>=0.34,<1`, and the lock has 0.54.0. The factory gets `(config,
  default_factory)` and returns the `SSLContext` to use.
- Python 3.15 adds `SSLContext.set_groups()`, `get_groups()` and
  `SSLSocket.group()`/`SSLObject.group()`. `get_groups()` lists every group
  OpenSSL *supports*, whatever is configured (checked on 3.15.2 with OpenSSL
  4.0.3), so it can't confirm a configuration. 3.13 and 3.14 have none of these.
- Checked by in-memory handshakes on 3.15.2 / OpenSSL 4.0.3:
  - The default server context already negotiates `X25519MLKEM768`, even with a
    client that lists `x25519` first. A classic-only client gets `x25519`.
  - `set_groups("X25519MLKEM768:x25519:secp256r1:secp384r1")` *loses* that: it
    negotiates `x25519` with the classic-first client.
  - `set_groups("X25519MLKEM768")` refuses a classic-only client
    (`NO_SUITABLE_KEY_SHARE`) and negotiates the hybrid group with a default client.
  - `OP_ALLOW_NO_DHE_KEX` isn't exposed by name; its OpenSSL value is `0x400`,
    and it's clear by default.
- CI runs the unit tests on 3.13, 3.14 and 3.15 ("Python 3.15 tests" is a
  required check). Locally: uv's 3.13.15 (OpenSSL 3.5.8), Homebrew's 3.14.10
  (OpenSSL 4.1.1) and `/usr/bin/python3.15` 3.15.2 (OpenSSL 4.0.3).
- Not touched: outbound clients, the proxy path, and `create_app()`, which
  doesn't serve TLS.

## Decisions
- **D-1: The setting is `tls_hybrid` / `PYTINCTURE_TLS_HYBRID`, with values unset,
  `prefer` or `require`, in config and environment only, with no `launch_service`
  keyword.** (user, #431 decision 2)
- **D-2: The public helper is `pytincture.tls.uvicorn_tls_options(config=None, *,
  certfile=None, keyfile=None, keyfile_password=None) -> dict`.** It returns keyword arguments for
  `uvicorn.run`/`uvicorn.Config`:
  - unset with a certificate: `ssl_certfile`, `ssl_keyfile` and, if given, `ssl_keyfile_password` only;
  - unset without one: `{}`;
  - `prefer` or `require`: those plus `ssl_context_factory`.

  It runs every startup check, raising `ValueError` before Uvicorn binds.
  `launch_service` calls it in the parent to fail early, and `main()` calls it to
  build the arguments, so there's one implementation. `config=None` reads
  `PytinctureConfig.from_env()`. (user: helper; Claude: signature)
- **D-3: `prefer` doesn't change the group list on any Python version.** It relies on
  OpenSSL 3.5+'s default order (#431 decision 3), because the handshakes above show an
  explicit list can lose the hybrid preference. On 3.15+ the factory then
  *verifies* it with an in-memory handshake (D-5). On 3.13/3.14 there's no way to
  read the negotiated group, so it relies on the OpenSSL version check and the
  documented handshake check. (Claude, verified 2026-12-07)
- **D-4: `require` on 3.15+ sets `set_groups("X25519MLKEM768")`,
  `minimum_version = TLSv1_3`, and clears `0x400` (`OP_ALLOW_NO_DHE_KEX`), so
  resumption still needs the hybrid key share.** Session tickets stay on (#431
  decision 4). On 3.13/3.14 `require` is a startup error that points to the proxy
  path. (user: #431 decisions 1 and 4; Claude: mechanism)
- **D-5: The check is a test handshake, not `get_groups()`.** On 3.15+, each time the
  factory builds a context it runs in-memory handshakes against it (memory BIOs, no
  socket, certificate verification off):
  - `prefer`: a client offering `x25519:X25519MLKEM768`, classic first, must
    negotiate `X25519MLKEM768`;
  - `require`: that client must negotiate it, and a client offering only
    `x25519` must be refused.

  A failure raises at startup with the negotiated group in the message. This
  catches a distro crypto policy that reorders groups. `uvicorn_tls_options` runs
  the same check early on a context it builds from the certificate files. Building
  these throwaway contexts is the only exception to "build no other SSLContext".
  (Claude)
- **D-6: No uvicorn floor bump.** When a mode is set and the installed Uvicorn
  has no `ssl_context_factory`, the startup error says the mode needs Uvicorn 0.47
  or later. Unset works with any allowed version. (Claude) Bumping the floor
  for everyone isn't worth it for an opt-in feature; if wrong, the bump is a
  one-line change.
- **D-7: Startup errors are `ValueError`, with these messages:**
  - mode without a certificate: "PYTINCTURE_TLS_HYBRID=<mode> needs ssl_certfile;
    behind a TLS-terminating proxy, set the mode on the proxy instead (see
    docs/production-deployment.md)";
  - OpenSSL older than 3.5: "... needs OpenSSL 3.5 or later; this Python uses
    <ssl.OPENSSL_VERSION> (check with python -c 'import ssl;
    print(ssl.OPENSSL_VERSION)')";
  - `require` before 3.15: "PYTINCTURE_TLS_HYBRID=require needs Python 3.15 or
    later on PyTincture's own listener; use prefer, or require on the proxy";
  - an unknown value: "PYTINCTURE_TLS_HYBRID must be prefer or require (or unset)";
  - an old Uvicorn (D-6);
  - a failed self-check (D-5).

  The unknown-value check lives in `PytinctureConfig` validation, so every entry
  point gets it. (Claude, from #432's list)

## Open questions
None.

## Steps
### [x] S-1: The setting and the startup checks
- Files: `pytincture/configuration.py` (`tls_hybrid`), new `pytincture/tls.py`
  (`uvicorn_tls_options`, the checks, and a factory placeholder that S-2 fills),
  `pytincture/__init__.py` (`launch_service` and `main` use it),
  `contracts/release-artifacts-v1.json` (adds `pytincture/tls.py` to both lists),
  new `tests/test_tls.py`.
- Check: `pytest tests/test_tls.py` on 3.13:
  - unset gives `{}` or the two file arguments, exactly as `main()` passed before;
  - each D-7 error appears for its case (OpenSSL version and Python version
    faked with monkeypatch, and a Uvicorn without the parameter faked too);
  - `launch_service` raises before starting a process;
  - `PytinctureConfig(tls_hybrid="maybe")` fails.

  Then the full suite, and the release-artifact check
  (`build`, `normalize_sdist`, `inspect_release_artifacts.py`).
- Needs: nothing.
- Done 2026-12-07: `pytest tests/test_tls.py` on 3.13.15 → 14 passed. That covers unset (empty, the two files, and the password forwarded), the mode read from the environment, each D-7 error with its exact text, the installed Uvicorn having the hook, `main()` passing the factory to `uvicorn.run`, and `launch_service` raising before any process starts. Likely failure 1: a real `launch_service` with `prefer` and a self-signed certificate served HTTPS on 127.0.0.1:18443, and `openssl s_client -groups X25519MLKEM768` negotiated `X25519MLKEM768` over TLSv1.3 (OpenSSL's default order, the factory still a no-op). Full suite: 1545 passed, 1 skipped. The release inspection (`build`, `normalize_sdist`, `inspect_release_artifacts.py`) passes.

### [x] S-2: The context factory and its handshake check
- Files: `pytincture/tls.py`, `tests/test_tls.py`.
- Interfaces: the factory's signature is `(config, default_factory) ->
  ssl.SSLContext`. It calls `default_factory()`, adjusts that context as in D-3 and
  D-4, and runs the D-5 check.
- Check (on 3.15: `UV_PROJECT_ENVIRONMENT=.venv-3.15 uv sync --frozen --extra dev
  --python 3.15`, then `pytest tests/test_tls.py`), with a self-signed certificate
  made by the `openssl` CLI (the tests skip if it's missing):
  - `prefer`: a real `uvicorn.Server` on 127.0.0.1 serving `create_app()`; a client
    offering `x25519:X25519MLKEM768` gets `sock.group() == "X25519MLKEM768"`, and a
    classic-only client still connects with `x25519`;
  - `require`: the same server gives the hybrid group to the first client, refuses
    the classic-only one, and refuses a TLS 1.2 client; `options & 0x400 == 0`;
  - the self-check fails at startup with a clear message when the default
    factory's context was set to `x25519` only (a crypto policy, faked);
  - on 3.13, the `prefer` factory leaves the context unchanged and skips the
    handshake check;
  - the full suite passes on 3.13 and 3.15.
- Needs: S-1.
- Done 2026-12-07: `pytest tests/test_tls.py` on 3.15.2 / OpenSSL 4.0.3 → 19 passed, 1 skipped (the 3.13 path). On 3.13.15 → 15 passed, 5 skipped (the 3.15 tests). The real servers behave as listed: `prefer` gives `X25519MLKEM768` to the classic-first client and `x25519` to the classic-only one; `require` refuses the classic-only and TLS 1.2 clients; `options & 0x400 == 0`, even when set beforehand. A faked classic-first policy fails with the D-5 message. Against the S-1 placeholder, 4 of the 5 3.15 tests fail; the `prefer` server test passes on both, because OpenSSL's default already picks the hybrid group (D-3). Full suite: 1546 passed, 6 skipped on 3.13; 1550 passed, 2 skipped on 3.15. A real `launch_service` with `require` on 3.15: `openssl s_client -groups X25519MLKEM768` negotiates it over TLSv1.3, and `-groups x25519` and `-tls1_2` are refused (0 bytes read, `Cipher is (NONE)`).

### [x] S-3: Contracts and docs
- Files:
  - `contracts/public-api-v1.json` (`"pytincture.tls": ["uvicorn_tls_options"]`);
  - `docs/public-api.md`;
  - `docs/configuration.md` (a table row);
  - `docs/production-deployment.md`: "Hybrid post-quantum TLS on PyTincture's own
    listener". This covers the modes, the Python and OpenSSL requirements and the
    errors, and gives the handshake check command
    `openssl s_client -connect host:port -groups X25519MLKEM768`, plus a
    classic-only one that `require` must refuse. It says the proxy path is #433;
  - `CHANGELOG.md`.
- Check: docs, configuration and contract tests pass (the public API contract
  test included).
- Needs: S-2.
- Done 2026-12-07: `contracts/public-api-v1.json` gets `pytincture.tls`; `docs/public-api.md` documents the helper with a `uvicorn.run` example. `docs/production-deployment.md` gets a new section (a modes table, the startup errors, the `openssl s_client` checks as run in S-2, and the D-11 guard), plus a line under "Reverse proxy" pointing to #433. The `docs/configuration.md` row landed in S-1. Also `CHANGELOG.md`. Docs, configuration and contract tests → 346 passed, 1 skipped.

## Likely failures
1. `main()` runs in a child process, and Python 3.14+ defaults to `forkserver` on
   Linux, so anything handed to the child must pickle → the factory is built inside
   the child from the configuration, never passed across. S-1 runs a real
   `launch_service` call with `prefer` on 3.13 up to the bind and stops it.
2. CI's 3.15 runner links a different OpenSSL, or lacks the `openssl` CLI → the
   handshake tests skip with a message rather than fail. The OpenSSL version is printed
   in the test header, so a skip is visible in the log → S-2.
3. Uvicorn's default factory needs `ssl_certfile` → `uvicorn_tls_options` refuses a mode
   without a certificate (D-7), so the factory is never installed without one → S-1.
4. A password-protected key file → `ssl_keyfile_password` is passed through
   unchanged (D-2's `keyfile_password`) → S-1 covers that it's forwarded.
5. Apps that build their own `SSLContext` and pass it some other way → not
   supported; the docs say to use the helper → S-3.

## Not doing
- The proxy path (#433), the test matrix (#434), the runbook (#435).
- A `launch_service` keyword (#431 decision 2).
- Raising the Uvicorn floor (D-6).
- Outbound (client) hybrid TLS.

## Decided while building
- **D-8: The Python version is read through `tls._python_version()`, so tests can fake it.** Patching `sys.version_info` breaks pytest itself. Unknown values are normalised in `PytinctureConfig`: blank means unset, and case is ignored (`Prefer` → `prefer`). Cost if wrong: none.
- **D-9: The early check is `tls._preflight(mode, certfile, keyfile, password)`.** It loads the files into a plain server context and runs `_adjust` on it, so a missing file or a failed handshake check stops `launch_service` in the parent. On 3.13/3.14 it does nothing. The S-1 tests stub it, since they use made-up file names and CI runs them on 3.15 too. Cost if wrong: none.
- **D-10: `_adjust` checks for the group API itself (`set_groups` and `SSLObject.group`), not the version.** Under `require` without it, it raises instead of silently serving classic TLS. `_check_environment` already stops that case first, so this only guards the factory being used directly. Cost if wrong: none.
- **D-11: Scripts calling `launch_service` on Python 3.14+ need `if __name__ == "__main__":`.** The child starts with `forkserver` there, and that is the case without this change too. Found while checking; S-3 mentions it in the production deployment section. Cost if wrong: none.
- **D-12: The context factory is a module-level class, `_HybridContextFactory(mode)`** (Stephen's review on #446). With `workers` above 1, Uvicorn pickles its config to send it to each worker process, and the nested function couldn't be pickled. The class holds only the mode, and each worker builds and checks its own context. `test_two_workers_start_and_serve_the_hybrid_group` starts a real two-worker server in both modes. Cost if wrong: none.
- **D-13: With mutual TLS, the startup probe turns client-certificate checks off only while it runs** (Stephen's review on #446). The probe checks only the key exchange, but its client has no certificate, so a server requiring one refused it, and startup reported the group as missing.
  - `_verify` sets `verify_mode` to `CERT_NONE` for its test handshakes and restores it before the context goes to Uvicorn.
  - A throwaway client certificate wouldn't help: the deployment's CA hasn't signed it, so the server would still refuse it.
  - The probe's in-memory sessions go to its discarded client only, so no session issued without a client certificate reaches a real client.
  - Tests in both modes: a client with a CA-signed certificate gets the hybrid group, a client without one gets no response, and the context Uvicorn receives still has `CERT_REQUIRED`.
  - Cost if wrong: if the restore were skipped the listener would stop checking client certificates. `test_the_probe_restores_client_certificate_checks` guards that.
