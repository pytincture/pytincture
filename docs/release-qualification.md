# 1.0 release-candidate qualification

The machine-readable evidence record is
[`release/qualification.json`](../release/qualification.json). CI validates it
with `scripts/check_release_gates.py`; a final `v1.0.0` tag cannot publish until
every gate below has durable evidence.

## 1.2.1 release preparation — 2026-12-23

A patch release with one change: a portable browser bundle may hold 1024 Python
source files, up from 256 (#464). The build, its report and the browser loader
share the number, and the build error names the limit that was hit and the
bundle's count. The 8 MiB limit on total source is unchanged, and browser wheels
for live microapps keep their 256 file limit. FastAPI, app-folder, live microapp
and Lambda defaults are unchanged.

Main at 5a2c9f8 passed all 29 checks in
[CI run 51367714669](https://github.com/pytincture/pytincture/actions/runs/51367714669),
with the attestation job skipped as usual. The version and metadata changes must
pass required CI again before merge and tag.

Not claimed qualified:
- a bundle of more than 256 files in a browser. CI installs a 1024-file bundle
  with the loader into the pinned MicroPython under Node and imports every
  module; the files are small synthetic modules, not a real widget wheel, and
  Pyodide was not run with such a bundle.
- what 1.1.0 and 1.2.0 left open, which this release doesn't change: hybrid TLS
  on AWS load balancers or a public host (#434), its runbook (#435), and the
  real save dialog on Chrome and Edge on Windows and macOS.

Known and not fixed in this release: a browser that visited before the server
upgrade keeps the older loader, which is served as immutable at an unversioned
path, and refuses a bundle of more than 256 files until its cache is cleared
(#469). The whole widget wheel still counts toward the limit, used or not
(#464). Live microapps don't tell the host about a 401 (#462), every 401 from a
BFF call counts as an expired session (#463), and npm publication has failed
for every 1.x release (#466).

Signed-tag qualification, release attestations and protected publication remain
required.

## 1.2.0 release preparation — 2026-12-22

A minor release. Portable browser applications can save a BFF method's binary
response to a file the user picks (`pytinctureBrowserBffDownload`), and they
now go to the login page when a BFF call gets a 401. A `StreamingResponse`
returned by a BFF method keeps a valid declared `Content-Length`, which changes
behaviour for a method that declares a wrong one. `docutils` moves to 0.23.1
for two published vulnerabilities; it is a development dependency only.
FastAPI, app-folder, live microapp and Lambda defaults are unchanged.

Main at cad8a0f passed all 29 checks in
[CI run 51112892217](https://github.com/pytincture/pytincture/actions/runs/51112892217),
with the attestation job skipped as usual. The version and metadata changes must
pass required CI again before merge and tag.

Not claimed qualified:
- the binary download with the real save dialog outside one check by hand, in
  Playwright's Chromium on Linux. CI uses a file handle from the browser's
  private file system. Chrome and Edge on Windows and macOS were not tried.
- what 1.1.0 left open, which this release doesn't change: hybrid TLS on AWS
  load balancers or a public host (#434) and its runbook (#435).

Known and not fixed in this release: portable bundles are limited to 256 source
files (#464), live microapps don't tell the host about a 401 (#462), and every
401 from a BFF call counts as an expired session (#463).

Signed-tag qualification, release attestations and protected publication remain
required.

## 1.1.0 release preparation — 2026-12-09

A minor release. Live microapps run their BFF calls sandboxed by default, with
Landlock and seccomp, and their workers no longer receive the platform's secrets:
the host verifies each caller and forwards only the identity. It also adds
`@bff_limits` per-method overrides, Python 3.15 support and opt-in hybrid
post-quantum TLS. The one breaking change is in the experimental live microapp
API (approved settings, no `session_secret`, and Landlock or `sandbox=False`).
FastAPI, app-folder, browser and Lambda defaults are unchanged.

Main at 7b1bf45 passed all 28 checks in
[CI run 48357708377](https://github.com/pytincture/pytincture/actions/runs/48357708377),
with the attestation job skipped as usual. The version and metadata changes must
pass required CI again before merge and tag.

Not claimed qualified:
- the sandbox on Docker or Fargate. It is tested on rootless Podman and GitHub's
  `ubuntu-24.04` runners only (#430, Q2), and has no minimum Landlock version yet
  (#430, Q1).
- hybrid TLS on AWS load balancers or a public host (#434). Its runbook (#435) is
  not written yet.

Signed-tag qualification, release attestations and protected publication remain
required.

## 1.0.3 release preparation — 2026-11-11

The release adds experimental, opt-in S3 environment bundles and a separate
prebuild command. Existing FastAPI, folder, browser and Lambda defaults remain
unchanged. Real AWS and private Tenzyn integration are not claimed qualified.

The feature head passed all 28 checks in
[CI run 42834325323](https://github.com/pytincture/pytincture/actions/runs/42834325323),
including Python 3.13/3.14, three browser engines, live microapp acceptance,
clean extras, artifacts, dependency audit and Lambda contract coverage. Local
feature validation passed 1,410 Python tests (one optional skip), 79 JavaScript
tests and both Chromium/Pyodide live-install flows. The release version and
metadata changes must pass current required CI again before merge and tag.
Signed-tag qualification, release attestations and protected publication remain
required. The owner explicitly requested merge and 1.0.3 publication on November 11. Browser qualification
jobs are pinned to Ubuntu 24.04 after the floating Ubuntu 26.04 runners stalled
on font-package mirror downloads. Chromium-only jobs use the runner libraries; the cross-browser jobs use the
matching digest-pinned Playwright image to provide WebKit's additional system
libraries. Host-requirement validation and the full browser matrix remain enabled,
without the failing APT refresh. The container home directory is owned by its
process user so Firefox can launch with its normal checks.

## 1.0.0 release preparation — 2026-10-17

The release branch targets Python and npm 1.0.0 and includes the Lambda
manifest/checked-bytecode tools, conditional extras, startup improvements,
separate login/BFF routing guidance, and CloudFront/CloudWatch documentation.
Normal FastAPI/ASGI, desktop and browser defaults remain supported.

The post-publication RC15 acceptance documents from successful
[main CI run 38427355625](https://github.com/pytincture/pytincture/actions/runs/38427355625)
are retained under `release/evidence/rc15` and referenced by the qualification
record. This closes the stale application, upgrade/rollback and performance
evidence gaps without inventing new test dates or resetting observation.

Local release preparation passed 1,332 tests on each of Python 3.13 and 3.14
(two optional skips per version), 64 JavaScript tests and 10 Chromium lifecycle
tests. The initial lock-check test required adding the installed uv executable
to PATH; the unchanged check then passed on both interpreters. The wheel,
sdist and npm package pass exact-inventory/version inspection, including the
new Lambda modules. These local results do not substitute for final remote CI.

The owner explicitly waived the deployed HTTPS/HSTS/proxy review on October 17
and reported personal application testing. This is recorded in
`release_exceptions`; the individual edge checks are not reported as passed.

The owner also explicitly waived the separate repository review policy gate for
1.0.0. Live protection requires zero approvals and disables CODEOWNER/last-push
approval; this is retained as a waived audit, not a passing policy review, in
`release/evidence/1.0.0/repository-policy-review.json`. No protection settings
were changed. Both exceptions are restricted to 1.0.0 and the latest RC;
security, defect, application and required CI checks remain enforced.

Current dependency, source/history secret, Dependabot and labeled-defect audits
passed. The owner go decision is recorded; publication must still wait for the
release commit's required CI, signed-tag CI, attestations and protected publisher
verification. The standard policy remains documented for subsequent releases.

## RC15 publication — 2026-10-13

`1.0.0rc15` was published from `661d1c812da3ef8a2d327e2a890bedf636fd4c7f`,
merged into main by [PR #398](https://github.com/pytincture/pytincture/pull/398).
It integrates every outstanding PR (#391–#397): the bundled tarfile backport,
removal of the LiteLLM/chat test stack, remaining conformance dependency CVE
fixes, and Dependabot updates. Public APIs and defaults remain compatible.

PR, main, signed-tag and release CI all passed, including both Python versions,
three browsers and the retained Book Library runtime matrix. The local suites
passed 1,293 Python tests (two optional skips) and 64 JavaScript tests. GitHub's
main-branch rescan reports zero open Dependabot alerts. Version-only scanners
may still flag the unchanged bundled Python version; see the documented
[backport provenance](pyodide-security.md).

Both public PyPI artifact hashes match the retained attested bytes. A fresh
Python 3.14 public-index installation passes defaults, configuration round-trip,
BFF/cache-mode, oversized-response, CSP isolation, and installed tarfile link
regressions. The browser patch does not upgrade the server Python interpreter.

- [Main validation](https://github.com/pytincture/pytincture/actions/runs/38424164078).
- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/38424202286).
- [Release CI and attestations](https://github.com/pytincture/pytincture/actions/runs/38425015755).
- [Protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/38425590264).
- [Retained artifacts and checksums](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc15).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc15/).
- [npm publication awaiting independent approval](https://github.com/pytincture/pytincture/actions/runs/38425590451).

The final 1.0 target remains October 17, 2026, tentatively. Final-release
observation evidence and approvals are unchanged.

## RC14 publication — 2026-10-12

`1.0.0rc14` was published from `a0531182d3bdead6517ee8b790dabb5afd13506b`,
merged into `main` by [PR #389](https://github.com/pytincture/pytincture/pull/389).
It integrates the wapyt quickstarts (#384), BFF overhead improvements (#386,
related to #385), Lambda streaming recipe (#387), and opt-in frame CSP controls
(#388). All 24 PR/main/signed-tag checks, the separate Lambda recipe checks,
and all 25 release CI/attestation checks passed, followed by protected PyPI
publication. The first release application run hit the test diagnostics rate
limit; the unchanged signed tag passed on retry. The fixture configuration is
corrected separately after publication; production limits remain unchanged.

Both public Python artifact hashes match the retained attested bytes. A fresh
Python 3.13 installation from the public index verifies RC14 defaults and
configuration round-trips, cold/warm BFF calls in both cache modes, oversized
response rejection, and opt-in CSP isolation. The full local suites passed
1,287 tests on each Python version, with two optional skips; 64 JavaScript tests
also passed. This does not qualify an application's PDF viewer or resolve the
remaining concurrency target in #385.

- [Main validation](https://github.com/pytincture/pytincture/actions/runs/38309614304).
- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/38309645197).
- [Release CI and attestations](https://github.com/pytincture/pytincture/actions/runs/38310555322).
- [Protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/38311769180).
- [Retained artifacts and checksums](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc14).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc14/).
- [npm publication awaiting independent approval](https://github.com/pytincture/pytincture/actions/runs/38311769175).

The final 1.0 target is October 17, 2026, tentatively. Observation evidence and
final-release approvals remain unchanged. See the [RC14 migration notes](migrations/0.10-to-1.0.md#rc13-to-rc14).

## RC13 publication — 2026-10-07

`1.0.0rc13` was published from `0cae8c7b1f971cdad89987cbe3866f3447d39d5e`.
All main, signed-tag and release checks passed, followed by protected PyPI
publication. Public wheel/sdist hashes match the retained attested artifacts,
and a fresh Python 3.13 public-index installation passed the release smoke test.
See [release CI](https://github.com/pytincture/pytincture/actions/runs/37627280842),
[PyPI publication](https://github.com/pytincture/pytincture/actions/runs/37628369421),
and [the release artifacts](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc13).
The detailed record is in `release/qualification.json`; npm publication remains
an independently approved distribution step.

## RC12 publication — 2026-10-05

`1.0.0rc12` was published on 2026-10-05 from
`d5df63a35421bdc4b0f01450d24b6631d646b333` after RC11 publication record #370
and release PR #371 merged. All 24 main-branch and signed-tag checks and all
25 release CI/attestation jobs passed, followed by protected PyPI publication.
The Python 3.13 and 3.14 suites each passed 1,162 tests. Full pinned example/chat
conformance passed across legacy Pyodide, portable Pyodide, and MicroPython.

Both public Python artifact hashes match the retained, attested files. A fresh
isolated Python 3.13 installation from the public PyPI index verifies the version,
keyword-only service-worker option, configuration round-trip, and application,
BFF, and appcode routes. RC12's behavior changes and migration guidance are in
[the migration notes](migrations/0.10-to-1.0.md).

Published RC12 evidence:

- [Release PR #371](https://github.com/pytincture/pytincture/pull/371).
- [Main-branch validation](https://github.com/pytincture/pytincture/actions/runs/37329490988).
- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/37329531689).
- [Release CI and attestations](https://github.com/pytincture/pytincture/actions/runs/37330729019).
- [Successful protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/37331711834).
- [Verified artifacts and checksums](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc12).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc12/).
- [npm publication awaiting independent approval](https://github.com/pytincture/pytincture/actions/runs/37331711705).

Service-worker regressions check first-load control and actual cached WASM reads
in Chromium, Firefox, and WebKit. Repeat-navigation control is checked in Chromium
and WebKit; [Playwright Firefox issue #37012](https://github.com/microsoft/playwright/issues/37012)
prevents that assertion in Firefox, reproduced independently without Pytincture.
Offline emulation is checked in Chromium; WebKit uses a marked cache-response
probe because of [Playwright issue #42775](https://github.com/microsoft/playwright/issues/42775).
These automation limitations do not constitute full native-browser qualification.

Existing observation dates and final 1.0 approvals are unchanged.

## Final 1.0 decision: NO-GO pending observation and edge evidence

`1.0.0rc11` was published on 2026-09-30 from
`3121974fe22b8c6799c3d98d8d9b4a393e39a870` after release PR #367 and the
urllib3 audit fix #369 merged. Signed-tag qualification and every release
CI/attestation job passed, followed by protected PyPI publication. Both public
Python artifacts match the attested hashes. A fresh isolated Python 3.13 install
from PyPI verifies the version, all seven approved payload defaults and an
exact-setting BFF item-limit error. Full application conformance passed across
legacy Pyodide, portable Pyodide and portable MicroPython. The unavailable private
Tenzyn application is not claimed as validated.

Published RC11 evidence:

- [Release PR](https://github.com/pytincture/pytincture/pull/367) and [release audit fix](https://github.com/pytincture/pytincture/pull/369).
- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/36769074242).
- [Release CI and attestations](https://github.com/pytincture/pytincture/actions/runs/36770242023).
- [Successful protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/36771421863).
- [Verified artifacts and checksums](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc11).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc11/).
- [npm publication awaiting independent approval](https://github.com/pytincture/pytincture/actions/runs/36771421936).

Final 1.0 approvals and observation dates are unchanged. See the
[RC11 payload defaults and diagnostics](configuration.md#rc11-resource-limits-and-diagnostics).

`1.0.0rc10` was published on 2026-09-21 from
`1ceaeac5534804f30c9e3ed47422adebd4ba2e69` after PR #364 merged. All 24 PR,
main and signed-tag checks passed, followed by all 25 release CI/attestation
jobs. Protected PyPI publication succeeded. Both public Python artifacts match
the retained hashes, and a fresh isolated Python 3.13 installation imports
`1.0.0rc10` and exercises the installed server-only import boundary. The verified
wheel, source distribution, npm tarball and checksums are attached to the release.

The full pinned example/chat matrix passed across all three runtime/delivery
modes. Shared browser fixtures validate the new guarded server-only import
fallbacks in portable Pyodide and MicroPython. BFF generation and real client
inputs remain intact. The build's static rule requires a local guard even inside
deferred functions; it does not prove arbitrary startup behavior or validate the
unavailable private Tenzyn application. See the
[RC10 configuration guidance](browser-runtimes.md#server-only-import-boundaries-rc10).

Published rc10 evidence:

- [Merged release PR](https://github.com/pytincture/pytincture/pull/364).
- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/35629463850).
- [Release CI, application conformance and attestations](https://github.com/pytincture/pytincture/actions/runs/35630591454).
- [Successful protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/35631679849).
- [Release artifacts and SHA256SUMS.json](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc10).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc10/).
- [npm publication awaiting independent environment approval](https://github.com/pytincture/pytincture/actions/runs/35631679926).

Existing observation dates, final-release approvals and conformance-dependency
audit limitations are unchanged by this candidate.

`1.0.0rc9` was published on 2026-09-21 from
`81c76748bac7f9d03708111138fac081851581d6` after PR #362 merged. All 24 PR and
signed-tag checks passed, followed by all 25 release CI/attestation jobs. Protected
PyPI publication succeeded. Both public Python artifacts match the retained hashes,
and an isolated Python 3.13 installation from PyPI imports Pytincture and reports
`1.0.0rc9`. Verified artifacts and `SHA256SUMS.json` are attached to the prerelease.

The complete pinned example/chat matrix passed in all three runtime/delivery
modes. Shared browser regressions verify the reported nested f-string expression,
formatting order, custom formatters, Unicode conversions and `await`; they do not
claim validation of the unavailable private Tenzyn application. See the
[RC9 migration guidance](browser-runtimes.md#upgrading-portable-applications-to-rc9)
for matching-runtime bundle rebuilds and profile-2 UUID behavior.

Published rc9 evidence:

- [Merged release PR](https://github.com/pytincture/pytincture/pull/362).
- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/35610728524).
- [Release CI, application conformance and attestations](https://github.com/pytincture/pytincture/actions/runs/35611986858).
- [Successful protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/35613132108).
- [Release artifacts and SHA256SUMS.json](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc9).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc9/).
- [npm publication awaiting environment approval](https://github.com/pytincture/pytincture/actions/runs/35613131751).

No observation dates, final-release approvals or existing conformance-dependency
audit limitations have been changed by this candidate.

`1.0.0rc8` was published on 2026-09-20 from
`bb59bd2b73fc356c13a2ed4ae36bb06acc66f047`. Signed-tag qualification, complete
release CI and artifact attestation passed. PyPI publication succeeded, public
wheel/sdist bytes match the retained hashes, and a fresh Python 3.13 installation
from the public index imports Pytincture and reports `1.0.0rc8`.

The full pinned Book Library and Wawesome Chat conformance matrix passed for
legacy Pyodide, portable Pyodide and portable MicroPython, including voice.
Portable delivery is opt-in; legacy Pyodide remains the default. Companion app
and widget integrations are retained as conformance patches rather than separately
published packages. See [the validation report](browser-runtime-validation.md)
for coverage and boundaries. These results do not replace production-edge or
observation-scope review, and the existing observation dates remain unchanged.

Published rc8 evidence:

- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/35510250996).
- [Release CI, full-app conformance and attestations](https://github.com/pytincture/pytincture/actions/runs/35510694984).
- [Successful protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/35511220297).
- [Release artifacts and SHA256SUMS.json](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc8).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc8/).
- [npm publication awaiting independent environment approval](https://github.com/pytincture/pytincture/actions/runs/35511220284).

After publication, GitHub's dependency-graph update reported advisories against
LiteLLM and python-dotenv pinned in `tests/conformance/requirements.txt`. Neither
package is installed by the released framework's default dependencies, as checked
in the fresh public-index installation. The separate test environment still needs
dependency remediation and a repeated application matrix; the passing framework
dependency audit must not be interpreted as covering that conformance lockfile.
No published artifact was changed or replaced.

`1.0.0rc7` was published on 2026-09-18 after signed-tag qualification and all
23 framework release CI jobs passed. Its exact artifacts and hashes are
attached to the GitHub prerelease, and PyPI publication and a clean public-index
install are verified. The optional client registry introduces shared local
state for machine credentials; existing browser sessions remain stateless by
default. Observation-scope review remains pending, and the separate Book Library
example draft still has remote browser/load acceptance findings. These results
do not assert final 1.0 approval or change the recorded observation dates.

Published rc7 evidence:

- [Signed-tag qualification](https://github.com/pytincture/pytincture/actions/runs/35294693486).
- [Release CI and attestations](https://github.com/pytincture/pytincture/actions/runs/35294928734).
- [Protected PyPI publication](https://github.com/pytincture/pytincture/actions/runs/35295139251).
- [Release artifacts and SHA256SUMS.json](https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc7).
- [Published Python package](https://pypi.org/project/pytincture/1.0.0rc7/).

Signed GitHub prereleases exist for `1.0.0rc1` through `1.0.0rc11`, and rc4
through rc11 are published on PyPI. Rc11 is the latest published candidate.
The previous rc6 evidence remains retained below. Its
self-hosted icon asset, browser, BFF, authentication, streaming, cache, and
capacity coverage passed the complete acceptance matrix. PyPI deliberately
uses a project-scoped API token, while npm uses OIDC.

The release manager approved the successful `pytincture_example` run, so the
formal 30-day observation period began at `2026-08-29T02:08:06Z` and cannot
complete before `2026-09-28T02:08:06Z`. RC2 has complete historical
standalone, authenticated BFF, federated SAML, upgrade/rollback, performance,
security/defect, and repository-policy evidence. Rc3 through rc6 each repeated
and passed that complete matrix after publication. The release remains NO-GO
until the time gate completes, a production-edge
review records the deployed HTTPS
redirect, HSTS, canonical-origin, and trusted-proxy controls, protected
registry approvals complete, and the release manager approves the final
decision. The rc6 asset-completeness fix preserves the approved observation scope, so it
does not reset the clock. The Starlette security blocker remains resolved by
requiring the patched 1.6 release line and allowing no dependency-audit
exceptions.

Published and retained rc1 evidence:

- signed tag and GitHub prerelease:
  <https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc1>;
- green tag qualification run:
  <https://github.com/pytincture/pytincture/actions/runs/33206734049>;
- release run, including successful PyPI publication and failed npm
  publication:
  <https://github.com/pytincture/pytincture/actions/runs/33206884950>;
- wheel SHA-256:
  `aa5e11139f14bf8317bdb77d57c49cd55311533370414506fed79b1a6fc9e64b`;
- source-distribution SHA-256:
  `d3546a1109efdee1d61fac15d3a8e7252d3c111d8158c060fd5cac6343187bbb`;
- retained npm tarball SHA-256:
  `085f5fb67a4b6e4878321579159e66e03892d6a7f60740c8421cb61cb3a7b587`;
- approved representative-application observation:
  <https://github.com/pytincture/pytincture_example/actions/runs/33228136035>;
  and
- durable observation-start approval:
  <https://github.com/pytincture/pytincture/issues/143#issuecomment-5459957268>.

The npm registry publication remains a distribution task before the final
release; the retained tarball hash is sufficient to keep its tested bytes tied
to this candidate while observation proceeds.

Published and retained rc2 evidence:

- signed tag and GitHub prerelease:
  <https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc2>;
- green tag qualification run:
  <https://github.com/pytincture/pytincture/actions/runs/33287942932>;
- green release/attestation/PyPI run and all representative-app evidence:
  <https://github.com/pytincture/pytincture/actions/runs/33288079592>;
- wheel SHA-256:
  `9fab32bc689a372099f3c0a8d8b72a9290168a6dd5cf35adb47fb7d75986d70e`;
- source-distribution SHA-256:
  `25f83c803d08ed192f82cf77039e7fc7a96d2af0df0a58fb6afd97537e19de6c`;
- retained npm tarball SHA-256:
  `a04cf74e0e4f8373c1f132ed0f0f9a1e3e3916acd377dfbc617f89b18aa36149`;
  and
- security, defect, and live repository-policy audit:
  <https://github.com/pytincture/pytincture/issues/143#issuecomment-5466263350>.

Published and retained rc3 evidence:

- signed tag and GitHub prerelease:
  <https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc3>;
- green tag qualification run:
  <https://github.com/pytincture/pytincture/actions/runs/33462978685>;
- green release/attestation run and all latest-candidate representative-app
  evidence:
  <https://github.com/pytincture/pytincture/actions/runs/33463168037>;
- wheel SHA-256:
  `e5aaa4efb9e64573180967a75fba785b0c7fab15c2d45b2eddcbdbc5482a1de3`;
- source-distribution SHA-256:
  `b745583bd5f61a1125e85b11db5097f8f5c3034534d1cbb3594ebdab22fa1b27`;
- retained npm tarball SHA-256:
  `47fcb8ddf64fea2bd590dbd313e3d36017ea3299931b18903d9c62536bfdd95f`;
- security, defect, and live repository-policy audit:
  <https://github.com/pytincture/pytincture/issues/143#issuecomment-5488070319>;
- protected PyPI publisher:
  <https://github.com/pytincture/pytincture/actions/runs/33463409672>; and
- protected npm publisher:
  <https://github.com/pytincture/pytincture/actions/runs/33463409587>.

The protected publisher jobs require environment approval. Their
pre-publication stages verify the trusted release run, exact retained hashes,
package identity, attestation, and version immutability before any registry
credential is available.

Published and retained rc4 evidence:

- signed tag and GitHub prerelease:
  <https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc4>;
- green tag qualification run:
  <https://github.com/pytincture/pytincture/actions/runs/33554591665>;
- green release/attestation run and all latest-candidate representative-app
  evidence:
  <https://github.com/pytincture/pytincture/actions/runs/33555029444>;
- wheel SHA-256:
  `cab434e127bdd0fe9c40826e1cace82d136f5e0f8b31e3439f507f4900e6427b`;
- source-distribution SHA-256:
  `141a78e0f127f7781a2624fff7ec9cb3e806cf5b87027241eab48be79e8c5c34`;
- retained npm tarball SHA-256:
  `e2acda3a62eb56009130b47191fdcf8a96dab852fc4cb07ce6f95e0242b9f8d6`;
- security, defect, and live repository-policy audit:
  <https://github.com/pytincture/pytincture/issues/143#issuecomment-5499998408>;
- successful protected PyPI token publisher:
  <https://github.com/pytincture/pytincture/actions/runs/33756840836>; and
- protected npm publisher:
  <https://github.com/pytincture/pytincture/actions/runs/33555394373>.

All 12 findings are remediated and closed by
<https://github.com/pytincture/pytincture/pull/276>. The rc4 compatibility
record explicitly preserves class-level BFF export, synchronous generated BFF
methods, pluggable widgetsets, signed browser-carried sessions, Redis-free load
balancing, and operation without sticky sessions.

Published and retained rc5 evidence:

- signed tag and GitHub prerelease:
  <https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc5>;
- green tag qualification run:
  <https://github.com/pytincture/pytincture/actions/runs/33758016348>;
- green release/attestation run and all latest-candidate representative-app
  evidence:
  <https://github.com/pytincture/pytincture/actions/runs/33758760808>;
- wheel SHA-256:
  `37652d89ee7906dd447bfd78f1ee6b25e514a13d598f4739f4d706039af4b0c1`;
- source-distribution SHA-256:
  `faab819a6447c4a58b4b086234776fc17704a69712c2181afda50b07b41ccbf0`;
- retained npm tarball SHA-256:
  `ef73523b6e0fd84b1fd35350ba5f50a2597dad5691bcc79cea3b5596a2c89f2a`;
- security, defect, and live repository-policy audit:
  <https://github.com/pytincture/pytincture/issues/143#issuecomment-5526305217>;
  and
- successful protected PyPI token publisher:
  <https://github.com/pytincture/pytincture/actions/runs/33759082873>.

Rc5 includes the two later 12-item remediation tranches recorded in
`security/review-2026-09-01-followup.json` and
`security/review-2026-09-02-capacity.json`. All findings are closed, all
compatibility constraints remain explicit, and the exact public PyPI wheel was
installed independently and reported `1.0.0rc5`.

Published and retained rc6 evidence:

- signed tag and GitHub prerelease:
  <https://github.com/pytincture/pytincture/releases/tag/v1.0.0rc6>;
- green release/attestation run and all latest-candidate representative-app
  evidence:
  <https://github.com/pytincture/pytincture/actions/runs/33775966072>;
- wheel SHA-256:
  `fd2a5e922fa9c1d1e3df8b287cfab4a1384b9d190f9ed029ca77caeb51fee287`;
- source-distribution SHA-256:
  `284c0bca61a2468eb06d1e160262b47aea5a788a4cab34466c1bfac8f9bd8140`;
- retained npm tarball SHA-256:
  `3f134ef03208b6be3c5c6d4354b6903a19fd3cfa921a00c8d81186dc71c055cb`;
- security, defect, and live repository-policy audit:
  <https://github.com/pytincture/pytincture/issues/143#issuecomment-5528559518>;
  and
- successful protected PyPI token publisher:
  <https://github.com/pytincture/pytincture/actions/runs/33776593822>.

Rc6 completes the self-hosted Material Design Icons CSS, source-map, and font
asset chain without restoring a third-party CDN dependency. The complete
acceptance matrix passed, and the exact public PyPI wheel was installed
independently and reported `1.0.0rc6`.

## Evidence required after each RC

For every release candidate, record:

- the PEP 440 version, publication timestamp, full commit SHA, and green CI URL;
- SHA-256 digests from the retained wheel, sdist, and npm tarball;
- standalone browser, authenticated BFF, and production-style SAML or OAuth
  acceptance results for the latest RC;
- upgrade from 0.10.7 and package/deployment rollback results;
- browser and service performance evidence satisfying the versioned budgets;
- an administrator-run release branch-protection audit;
- a production-edge review proving HTTPS redirects, HSTS, canonical origin,
  and trusted proxy-header handling for the latest RC, captured with the live
  `scripts/audit_production_edge.py` probe and its versioned evidence schema;
- a security review reporting zero open critical/high findings; and
- a defect audit reporting zero open P0/P1 issues.

Every exercise needs an ISO-8601 UTC timestamp, `passed` status, tested RC
version, and durable evidence URL. Do not use local-only logs as final evidence.

## Automated exercise evidence

Qualification jobs emit documents governed by
[`contracts/qualification-evidence-v1.schema.json`](../contracts/qualification-evidence-v1.schema.json).
Each document records the exercise type, pass/fail status, tested Python and npm
versions, UTC timestamp, full tested commit, durable Actions run URL and run
identity, and SHA-256 hashes for the wheel, source distribution, npm tarball,
and every embedded raw result.

The shared `scripts/build_qualification_evidence.py` producer is used for the
standalone, authenticated BFF/browser-performance, federated SAML,
upgrade/rollback, and service-performance tracks. These generated files are
candidate evidence: a release reviewer still links the retained artifact and
records the approved exercise in `release/qualification.json`. A passing CI
run alone does not start an observation period or change the NO-GO decision.
The clock starts only when `observation_started_at` and a durable
`observation_approval_url` are recorded after release-manager approval.

The repository labels `priority:P0`, `priority:P1`, `security:critical`,
`security:high`, and `release-blocker` are release-blocking. Release-event CI
audits open issues for those labels before publishing.

The versioned `contracts/repository-policy-v1.json` defines the target branch
protection. The complete CI workflow is on `main`; an administrator must apply
and audit the release profile before final 1.0 qualification. It requires every
Python, JavaScript, browser, artifact, optional-extra, security, production, and
upgrade/rollback check,
including the repository/history secret scan, plus a fresh CODEOWNER approval
from someone other than the last pusher.

The built-in Actions token cannot read administration policy, so the resulting
audit URL is recorded under `repository_policy_reviews` rather than relying on
an under-privileged CI API call.

Every pull request audits all Python runtime extras and npm dependencies. The
`security/pip-audit-allowlist.json` advisory list is empty; any new finding fails
CI. Release-tag auditing also treats any future exception as a blocker even if
its tracking issue is accidentally closed.

## RC sequence

1. Merge the candidate changes and select the next unused canonical Python
   version with `scripts/set_release_version.py`. RC1–RC12 are already published;
   do not reuse their immutable versions.
2. Build synchronized artifacts. For example, Python/browser version
   `1.0.0rc13` maps to npm `1.0.0-rc.13`; use the chosen next version for a new
   candidate. See the [release procedure](releasing.md).
3. Push the signed tag and wait for tag-triggered version/qualification gates,
   blocker audit, and full CI. Then publish the GitHub prerelease. Copy artifact
   hashes and CI evidence into the qualification record in a follow-up PR.
4. Run representative applications and begin the observation log.
5. Resolve discovered blockers, publish/record the next release candidate, and
   repeat every latest-RC exercise. Rc4 records the initial 2026-09-01 review
   remediations; rc5 records the follow-up and capacity hardening, and rc6
   records the self-hosted icon asset-completeness fix and passed the complete
   latest-candidate matrix.
6. After at least 30 days from the approved observation start, complete
   security/defect audits, execute rollback, and record an explicit `go` or
   `no-go` decision with approvers.
7. Set `1.0.0`, build synchronized artifacts, and create the final tag. CI
   refuses publication if the record is incomplete, stale, or says no-go.

## Automated upgrade and rollback

Every CI run installs published `pytincture==0.10.7`, runs a documented public
service/package probe, force-installs the candidate wheel into the same
environment, repeats the probe, reinstalls 0.10.7, and proves the rollback
result matches the baseline. JSON results are retained as the
`upgrade-rollback-results` artifact. RC qualification links the successful run
from the evidence record.

## Commands

```bash
python scripts/check_release_gates.py
python scripts/check_release_gates.py --release-ref v1.0.0rc13
python scripts/check_release_gates.py --release-ref v1.0.0
GITHUB_TOKEN=... python scripts/audit_release_blockers.py
```

The first command validates static controls and version alignment; it does not
declare the final release ready. The RC command must match the version in the
checkout. The `v1.0.0` check is for the final release checkout and must fail
while its qualification gates remain incomplete. The last command succeeds
only when the GitHub issue audit finds no labeled blocker.
