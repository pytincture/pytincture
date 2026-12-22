# Release and rollback procedure

Only a maintained release commit with green required CI is publishable.

1. Choose the canonical PEP 440 version and run
   `python scripts/set_release_version.py <version>`. It updates Python/project
   metadata, maps npm SemVer, rebuilds runtime bundles, updates examples, and
   refreshes `uv.lock`. `uv lock --check` must pass and release builds install
   the exact hash-bearing graph.
2. Update `CHANGELOG.md`, compatibility versions, migration notes, and the
   release qualification record.
3. Audit the live branch protection against the release contract before final
   1.0 qualification. An administrator can apply the target policy with:
   `GITHUB_TOKEN=... python scripts/repository_policy.py --profile release --apply`.
   The policy requires one CODEOWNER approval, dismisses stale approvals, and
   requires approval from someone other than the last pusher. Keep at least two
   active maintainers in `CODEOWNERS` so author review cannot deadlock a release.
4. Run Python 3.13/3.14, JavaScript, browser lifecycle, Chromium/Firefox/WebKit
   Pyodide E2E, clean artifact/extras, and production topology gates.
5. Create and push a signed `v<version>` tag at the green commit (see
   [Signing the release tag](#signing-the-release-tag)). Wait for the
   tag-triggered CI, version/qualification gate, and blocker audit to pass.
6. Publish a GitHub release from that qualified tag. The release event rebuilds
   artifacts with the commit timestamp and verifies byte reproducibility,
   content, and hashes. Release CI signs GitHub artifact attestations after
   every qualification job succeeds. After that run completes,
   `pypi-publish.yml` and `npm-publish.yml` independently verify the published
   tag, exact commit, protected-default-branch ancestry, CI workflow identity,
   attestation, package identity, filename, and version. They publish only the
   exact retained wheel/sdist and npm tarball. Both use Trusted Publishing
   (OIDC). PyPI also receives a publishing attestation for each file. Both
   workflows support idempotent retries by published release tag and resolve
   the trusted release run themselves.
7. Verify PyPI/npm metadata and install each artifact from the public index in
   a new environment. Confirm that the PyPI release's Security tab shows a
   publishing attestation for the wheel and source distribution. Attach the
   generated `SHA256SUMS.json` to the release.

Prerelease npm artifacts are published under the `next` dist-tag; only stable
releases update `latest`.

Never configure either publisher to accept a caller-selected CI run or locally
rebuilt file, and never upload a replacement under an existing version.

Pytincture does not currently publish an official container image. Do not add
container pull or run guidance until a protected tagged-release workflow
publishes immutable version and digest references, generates an SBOM, and
signs or attests the image. Mutable tags are not production pins.

The publishers use protected `pypi` and `npm` GitHub environments. The PyPI
environment requires owner approval. Restrict deployments to the protected
default branch and protect creation, update, and deletion of `v*` release tags.
GitHub sends deployment review requests to the environment's reviewers. Open
the workflow run from the notification, select **Review deployments**, choose
the environment, then select **Approve and deploy**. The same run resumes
automatically. See [GitHub's deployment review guide](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments).
Publication actions are pinned to full commit SHAs, and values derived from
release or artifact metadata are passed to shell steps through environment
variables. Run manual tag-based retries from the protected default branch; the
tag is an input, not the workflow execution ref.

In [Pytincture's PyPI Publishing settings](https://pypi.org/manage/project/pytincture/settings/publishing/),
add a GitHub Actions Trusted Publisher with these values.

| Field | Value |
| --- | --- |
| Owner | `pytincture` |
| Repository | `pytincture` |
| Workflow name | `pypi-publish.yml` |
| Environment | `pypi` |

The protected publish job requests a short-lived credential through OIDC. It
uploads the wheel and source distribution after verifying their GitHub build
attestations. The pinned publish action attaches PyPI publishing attestations
to both files. After the first successful Trusted Publishing release, revoke
the old project token on PyPI and delete the `PYPI_PASSWORD` environment secret
in GitHub.

## Signing the release tag

Release tags are annotated and signed with an SSH key. A maintainer sets this
up once per machine.

**One-time setup**

1. Create a signing key with a passphrase:
   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_signing -C "git signing key"
   ```
2. Add it to your GitHub account as a **signing** key. An authentication key
   does not make tags show as verified.
   ```bash
   gh auth refresh -h github.com -s admin:ssh_signing_key
   gh ssh-key add ~/.ssh/id_ed25519_signing.pub --type signing --title "<machine> signing"
   ```
3. Tell git to sign with it, in this repository only:
   ```bash
   git config gpg.format ssh
   git config user.signingkey ~/.ssh/id_ed25519_signing
   ```
4. Check `git config user.email`. GitHub verifies the tag only if that address
   is a verified email on your account; the account's `noreply` address counts.

Keep the private key backed up and out of the repository.

**For each release**, once required CI is green on the merge commit on `main`.
Run the commands one at a time, so a tag that fails to sign is never followed
by a push.

```bash
git fetch origin
git tag -s v<version> <full commit sha> -m "Pytincture <version>"
git cat-file -p v<version> | head -12
git push origin v<version>
```

`git cat-file` should show the commit as `object`, you as `tagger`, and a block
starting `-----BEGIN SSH SIGNATURE-----`. After the push, confirm GitHub agrees:

```bash
sha=$(gh api repos/pytincture/pytincture/git/refs/tags/v<version> -q .object.sha)
gh api repos/pytincture/pytincture/git/tags/$sha -q '.verification | "\(.verified) \(.reason)"'
```

It should print `true valid`. Then wait for the tag-triggered CI before
publishing the GitHub release.

**If signing fails with `agent refused operation`.** A desktop SSH agent can
list every key in `~/.ssh` without having unlocked it. Git then hands the
signing to the agent, which refuses. Bypass the agent for the one command, so
git reads the key and asks for the passphrase in the terminal:

```bash
SSH_AUTH_SOCK= git tag -s v<version> <full commit sha> -m "Pytincture <version>"
```

Nothing is created when signing fails, so the command can simply be run again.
A tag that has been pushed is another matter: do not move or delete it on your
own. If it is unsigned or on the wrong commit, stop and agree the next step
with another maintainer before anything is published from it.

## 1.0.0 owner exceptions

For 1.0.0 only, the owner explicitly waived the deployed HTTPS/HSTS/proxy
review and the independent CODEOWNER repository-policy gate after reporting
personal application testing. The qualification record retains the approvals,
scopes and actual policy audit. These are exceptions, not passing test results.
Required CI and the signed-tag/attested publication procedure remain mandatory.
No live branch protection settings were changed.

## Failed publication

Do not overwrite an immutable PyPI/npm version. If one registry succeeds and
the other fails, diagnose credentials/registry state, retry the exact retained
artifact when safe, and record the partial release. If artifact bytes or code
must change, bump the version and issue a new release.

## Runtime rollback

Follow the [production rollback runbook](production-deployment.md#rollback).
Registry artifacts are immutable and are not deleted as a normal rollback;
deploy the last known-good pinned version, preserve current/previous signing
keys, verify readiness/login/BFF/streaming, and document the incident.

For release candidates, Python uses PEP 440 (`1.0.0rc1`) while npm uses the
SemVer-equivalent (`1.0.0-rc.1`). The browser runtime continues to report the
canonical Python/framework version. `npm run build` and artifact inspection
enforce this mapping. The [qualification procedure](release-qualification.md)
defines evidence and the current go/no-go state.

## Local npm artifact inspection

The only supported npm registry publication path is
`.github/workflows/npm-publish.yml`. Repository scripts never run `npm publish`
and local builds never receive registry credentials. To inspect the exact
package contents without publishing, run:

```bash
cd pytincture/frontend
npm ci --ignore-scripts
npm run build
npm pack --dry-run
```

## Combined dependency maintenance

Scheduled uv, npm and GitHub Actions version updates share the weekly
`dependency-refresh` multi-ecosystem group in `.github/dependabot.yml`. The uv
entry maintains `uv.lock` alongside `pyproject.toml`; do not add a duplicate pip
entry for the same project. Security updates can still arrive outside that
scheduled batch. See GitHub's [multi-ecosystem update guide](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/configuring-multi-ecosystem-updates).

For existing individual bump PRs, consolidate the requested versions into one
release branch, choose the newer version where PRs overlap, regenerate locks
and vendored assets, and run the full integration matrix on that combined PR.
Keep the original PRs open until the batch merges, then close any that Dependabot
has not already retired as superseded. A passing test on an individual bump
does not establish that the combined dependency graph works. No separate manual
application test is required for each bump when the combined acceptance suite
passes; targeted investigation is needed if the combined tests fail.

The ordinary signed-tag and attested publication checks still run for the
release. Grouping does not remove required CI or protected registry approvals.
