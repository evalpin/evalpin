# ADR-0010: GitHub Action, immutable releases, SHA pins, and the job summary

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

Users want to run `evalpin check` on each pull request with little set-up. For a pull
request from a fork, a workflow with the event `pull_request` gets no secrets and only a read token [1, 2]. So this
workflow cannot write a comment on the pull request.

A tag is a weak pin, because a person with write access can move it. In March 2025, malicious versions of
`tj-actions/changed-files` were in use for about three days [3]. In March 2026, an attacker moved 76 of 77 tags of
`aquasecurity/trivy-action` [4]. GitHub recommends the full commit SHA as the pin for an action [5].

Immutable releases lock the tag and the files of a release [6]. But the report about trivy-action says that the
"Immutable" badge does not prevent a force-push of a tag [4]. So we do not use this function as the only control.

## Decision

1. The first version has no Action. The docs give a job with three steps: checkout, installation of uv, and
   `evalpin check`. The [CI recipe](../ci-recipe.md) has the text.
2. The example job uses the event `pull_request` and the permission `contents: read`. It needs no secret, and it
   never uses `pull_request_target`. With that event, a workflow can have secrets and a write token [1, 7].
3. Each action in our workflows and examples has a full commit SHA and a comment with the version.
4. `check` writes its report to the job summary. The limit of GitHub is 1 MiB for each step [8], and evalpin cuts
   the report at 500 KiB. A comment on the pull request can come later, through a separate workflow.
5. Releases are immutable. We publish full version tags only, and no moving tag such as `v1`.
6. The later Action is a composite action, with `action.yml` in the root of this repository [9].
7. The Action installs one exact version of evalpin and runs only `check`. It never runs `record`, and it never
   runs code of the pull request. Its inputs go to the shell through environment variables.
8. The docs tell users to pin the Action to a full commit SHA.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| A composite Action in the first version | One line in the workflow of the user. | One more component that the user must trust. The three steps do the same work. |
| A Docker action | A fixed environment. | Only for Linux, and slower to start [10]. |
| A JavaScript action | Starts fast [10]. | A second language in the project ([ADR-0001](ADR-0001-language-and-runtime.md)). |
| A separate repository for the Action | A clean page in the Marketplace. | Two release processes. |
| A moving tag `v1` | Many actions do this. | It does not agree with immutable releases [11], and an attacker can move a tag [3, 4]. |
| A comment on the pull request with `pull_request_target` | The result is easy to see. | Secrets and a write token are near the code of a fork [7]. |

## Consequences

Good:

- The check needs no secret and no write permission. So it works for a pull request from a fork.
- The rule for pins is clear.

Bad:

- The user writes three steps in place of one line.
- Each run installs uv and evalpin, which takes time.
- The user must update the SHA, or let Dependabot do it. Dependabot sends no security alert for an action with a
  SHA pin [5].
- The job summary is more difficult to find than a comment.
- The job needs `fetch-depth: 0`, so that the clone has the base branch.
- A new name for a repository breaks each `uses:` line, because GitHub does not redirect it [12].

## State on 2026-12-20

- The example job, the job summary, and the limit of 500 KiB are in the code and in the docs. `check` can also
  write the report to a file with `--report-md`.
- The setting for immutable releases is on.
- Comments on the pull request ([#66](https://github.com/evalpin/evalpin/issues/66)) are planned.
- Added on 2026-12-30: `check` can write a JSON report with `--report-json`
  ([#61](https://github.com/evalpin/evalpin/issues/61)).
- Added on 2026-12-26: the Action is in the repository ([#30](https://github.com/evalpin/evalpin/issues/30)), and version
  0.2.0 is the first release that contains it. The docs still have the three steps, for users who do not want one
  more component.
- Added on 2026-12-26: decision 7 is different in one point. If the user gives no version, the Action installs the
  code of its own commit. So the SHA of the Action also gives the exact code of evalpin.
- Added on 2026-12-26: with the Action, a pull request does not need `fetch-depth: 0`. A merge queue needs it, and
  it needs the input `base-ref`.
- The example job installs the dependencies of evalpin with no hash check.
- Added on 2026-12-30: with no `version`, the Action installs the dependencies and the build backend from `uv.lock`,
  with a check of each hash ([#65](https://github.com/evalpin/evalpin/issues/65)). It uses `uv sync --frozen`,
  because `--locked` fails if the job has its own settings for uv, such as `UV_DEFAULT_INDEX`. Our CI uses `--locked`,
  so it finds a `uv.lock` that is not current. With `--no-build`, uv does not get a build tool with no hash.
  We tried `uv tool install --constraints` with uv 0.13.15 too: it accepts a file with hashes, but it ignores a wrong
  hash.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | A workflow of a fork with `pull_request` gets no secrets, except a `GITHUB_TOKEN`. `pull_request_target` runs in the context of the base repository. | <https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows> | 2026-12-13 |
| 2 | The `GITHUB_TOKEN` of a pull request from a fork has only read permission by default. | <https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax> | 2026-12-13 |
| 3 | Malicious versions of `tj-actions/changed-files` were in use from 2025-03-12 to 2025-03-15 (CVE-2025-30066). | <https://www.cisa.gov/news-events/alerts/2025/03/18/supply-chain-compromise-third-party-github-action-cve-2025-30066> | 2026-12-13 |
| 4 | On 2026-03-19, an attacker moved 76 of 77 tags of trivy-action. One section of the page has the number 75. The page also has the statement about the badge. | <https://www.aquasec.com/blog/trivy-supply-chain-attack/> | 2026-12-20 |
| 5 | GitHub recommends a full commit SHA. An action with a SHA pin gets no Dependabot alerts. | <https://docs.github.com/en/actions/reference/security/secure-use> | 2026-12-13 |
| 6 | An immutable release locks its tag to a commit and protects its files. | <https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/immutable-releases> | 2026-12-20 |
| 7 | GitHub warns about code of a fork in a workflow with `pull_request_target`. | <https://docs.github.com/en/actions/reference/security/secure-use> | 2026-12-13 |
| 8 | A step can write a maximum of 1 MiB to the job summary. | <https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands> | 2026-12-13 |
| 9 | The Marketplace needs one `action.yml` in the root of the repository. | <https://docs.github.com/en/actions/how-tos/create-and-publish-actions/publish-in-github-marketplace> | 2026-12-13 |
| 10 | Docker actions run only on Linux and are slower. JavaScript and composite actions run on Linux, macOS, and Windows. | <https://docs.github.com/en/actions/sharing-automations/creating-actions/about-custom-actions> | 2026-12-13 |
| 11 | With immutable releases, you cannot force-push a tag of a release. | <https://docs.github.com/en/actions/sharing-automations/creating-actions/releasing-and-maintaining-actions> | 2026-12-20 |
| 12 | GitHub does not redirect `uses:` after a new repository name. | <https://docs.github.com/en/repositories/creating-and-managing-repositories/renaming-a-repository> | 2026-12-13 |
