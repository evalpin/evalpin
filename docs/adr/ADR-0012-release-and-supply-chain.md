# ADR-0012: Releases and the supply chain

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

evalpin runs in the CI of other projects, so an attack on evalpin is also an attack on them. In 2025 and 2026, there
were attacks on actions, packages, and tools that many CI jobs use: `tj-actions/changed-files` [1], Nx [2], the npm
worm Shai-Hulud [3], Trivy and its actions [4], and LiteLLM on PyPI [5].

One person maintains evalpin. So the release process must be automatic, with few manual steps, and it must be
safe by default.

## Decision

1. **Versions.** Use Semantic Versioning [6], with 0.x versions until the file formats are stable. Use
   Conventional Commits for the titles of pull requests [7]. This is a convention, and no check enforces it.
2. **A tag starts the release.**
   - A pull request prepares the version, the changelog, and the lock file. All required checks run on it.
   - After the merge, the maintainer pushes the tag `vX.Y.Z`. A ruleset restricts who can make, change, or delete
     a `v*` tag.
   - The first job stops the release if the tag, the versions, or the changelog do not agree.
3. **Build one time.** One job builds the package and its checksums. All later jobs use these same files.
4. **Attest, then publish.** A job makes a GitHub attestation for the files [8]. The next job sends them to PyPI with
   trusted publishing. This method uses a token that is valid for 15 minutes, and no stored password [9]. The job
   runs in the environment `pypi`, which permits only `v*` tags and needs an approval [10]. PyPI attestations are on
   by default with this method [11].
5. **Verify, then finish.** A job installs the package from PyPI on Linux and runs the commands of the README. The
   GitHub release is the last step, because an immutable release cannot change later [12].
6. **No stored secrets.** The workflows need no secret of the repository. Each workflow starts with no permissions,
   and each job gets only the permissions that it needs.
7. **No cache in a release.** A bad file in a cache must not get into a release.
8. **Pins.** Each action has a full commit SHA, and a setting of the repository requires this. The Python
   tools for development come from the lock file with hashes. Dependabot waits 7 days before it proposes a new
   version, and 30 days for a major version of a Python package.
9. **Scans.** These scans run on each pull request: zizmor for the workflows, pip-audit for known vulnerabilities,
   and gitleaks for secrets. GitHub also scans for secrets at each push.
10. **A bad release.** PyPI files and release tags do not change. The correction is always a new patch version, and
    the maintainer can yank the bad version.

## Alternatives

| Topic | Alternative | Why we did not select it |
|-------|-------------|--------------------------|
| Release tool | release-please [13] | It can replace the manual steps later. For the first releases, a manual pull request has fewer parts. |
| | python-semantic-release [14] | One command selects the version and makes the tag. We want a person to read the version and the changelog first. |
| Login to PyPI | An API token in a secret | A stored secret can leak. In the Nx attack, a workflow gave away such a token for npm [2]. |
| Tags | A workflow makes the tag | Then a workflow with write permission can start a release. |
| Signatures | cosign | A second tool for the same result. |
| | A reusable workflow for SLSA Build Level 3 | More parts. The PyPI action cannot run in a reusable workflow [11]. |
| Order | The GitHub release before PyPI | If PyPI fails, there is an immutable release with no package. |
| Dependencies | The `dependency-review` action | The docs of GitHub do not list uv as supported [15]. Our pip-audit check takes the versions directly from `uv.lock`. |

## Consequences

Good:

- There is no stored password that a person can steal from CI.
- A user can verify which commit and which workflow built a file. See
  [SECURITY.md](../../SECURITY.md#verify-a-release).
- A correction needs no force-push.

Bad:

- The person who pushes the tag can also approve the job `pypi`. So the approval is a pause, not a second review.
- The manual pull request takes time for each release.
- GitHub attestations alone give SLSA Build Level 2, not Level 3 [16].
- The required checks run code from the pull request. A green check proves little for a pull request that changes
  `.github/` or `scripts/`. The maintainer must read these changes first.
- A yanked version still installs for a user who pins this exact version.
- Trusted publishing and attestations show where a file comes from. They do not prove that its code is safe.

## State on 2026-12-20

- The workflow `release.yml` has the jobs of decisions 2 to 5, but no release ran yet. A rehearsal is open
  ([#37](https://github.com/evalpin/evalpin/issues/37)).
- The rulesets, the environment `pypi`, immutable releases, and the scans are on. The required checks are
  `ci-result`, `dco`, `zizmor`, `pip-audit`, and `secret-scan`.
- The first text had a check for the titles of pull requests. We removed it, because no tool reads the titles.
- These items are planned:
  - CodeQL, OpenSSF Scorecard, an SBOM, and a license check
    ([#56](https://github.com/evalpin/evalpin/issues/56))
  - release-please ([#97](https://github.com/evalpin/evalpin/issues/97))
  - a container image ([#64](https://github.com/evalpin/evalpin/issues/64))

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | Malicious versions of `tj-actions/changed-files` in March 2025 (CVE-2025-30066). | <https://www.cisa.gov/news-events/alerts/2025/03/18/supply-chain-compromise-third-party-github-action-cve-2025-30066> | 2026-12-13 |
| 2 | Malicious Nx packages on 2025-08-26. A workflow with `pull_request_target` was the start, and the npm token leaked. | <https://nx.dev/blog/s1ngularity-postmortem> | 2026-12-13 |
| 3 | The worm Shai-Hulud changed more than 500 npm packages in September 2025. | <https://www.cisa.gov/news-events/alerts/2025/09/23/widespread-supply-chain-compromise-impacting-npm-ecosystem> | 2026-12-13 |
| 4 | Malicious Trivy release and moved tags on 2026-03-19. | <https://www.aquasec.com/blog/trivy-supply-chain-attack/> | 2026-12-20 |
| 5 | Malicious LiteLLM versions on PyPI on 2026-03-24. | <https://docs.litellm.ai/blog/security-update-march-2026> | 2026-12-13 |
| 6 | Semantic Versioning 2.0.0. The major version 0 is for initial development. | <https://semver.org/> | 2026-12-13 |
| 7 | Conventional Commits 1.0.0. | <https://www.conventionalcommits.org/en/v1.0.0/> | 2026-12-13 |
| 8 | The action `actions/attest` and the command `gh attestation verify`. | <https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations> | 2026-12-13 |
| 9 | The token of trusted publishing is valid for 15 minutes. | <https://docs.pypi.org/trusted-publishers/> | 2026-12-13 |
| 10 | PyPI recommends an environment with an approval, protected tags, and separate jobs for build and publish. | <https://docs.pypi.org/trusted-publishers/security-model/> | 2026-12-13 |
| 11 | The PyPI action makes attestations by default, and it cannot run in a reusable workflow. | <https://github.com/pypa/gh-action-pypi-publish> | 2026-12-13 |
| 12 | The tag and the files of an immutable release cannot change. | <https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/immutable-releases> | 2026-12-20 |
| 13 | release-please opens release pull requests from Conventional Commits. | <https://github.com/googleapis/release-please> | 2026-12-13 |
| 14 | The command `semantic-release version` makes the release tag. | <https://python-semantic-release.readthedocs.io/en/latest/concepts/getting_started.html> | 2026-12-20 |
| 15 | The list of ecosystems of the dependency graph has no `uv`. | <https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/dependency-graph-supported-package-ecosystems> | 2026-12-13 |
| 16 | Artifact attestations alone give SLSA v1.0 Build Level 2. Level 3 needs a reusable workflow. | <https://docs.github.com/en/actions/concepts/security/artifact-attestations> | 2026-12-13 |
