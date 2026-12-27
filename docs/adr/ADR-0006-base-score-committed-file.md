# ADR-0006: The base score comes from a committed file

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

The gate must compare the scores of a pull request with the scores of the base branch. CI has no API key and
makes no live call. The comparison must also work for a pull request from a fork.

Other tools can also compare a run with a baseline. The GitHub Action of Langfuse needs the keys of a Langfuse
instance [1]. The GitHub Action of Braintrust needs an API key of Braintrust [2]. evalpin must work with no
account.

## Decision

1. `evalpin record` writes `.evalpin/scores.json`, and the user commits this file.
2. `evalpin check` calculates the scores again from the recordings. If they are different from the file, the
   result is exit 3.
3. `check` reads the score file of the base branch from the local git repository. The base ref is the
   value of `--base-ref`, or `origin/` and the value of the environment variable `GITHUB_BASE_REF` [3].
4. If the base ref is set and git cannot find it, the result is exit 2, with the fix in the message.
   Without this rule, the gate can become weaker and nobody sees it.
5. If there is no base ref or no base score, `check` does not apply `max_drop`. It always prints a notice or a warning.
6. The score file contains the gates and the number of cases. So their changes are in the diff.
7. `record` and `check` refuse a symbolic link under `.evalpin/`.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| Replay the base branch in a second worktree | No score file is necessary. | Two runs, a second checkout, and more code. |
| A hosted service for baselines | History and charts. | It needs an account. |
| An artifact of an earlier workflow run | No file in git. | It needs a token and more code. A reviewer does not see it in the diff. |
| The cache of GitHub Actions | Simple to use. | It has a size limit of 10 GB for each repository [4]. A reviewer cannot read it. |
| Scores only in the job summary | Simple. | There is no base value for a comparison. |

## The risk that we accept

Recordings and the score file have no signature. A contributor can write a false reply and a score file that
matches it. `check` cannot find this. These controls reduce the risk:

- The report of `check` lists the changed recordings.
- The reviewer reads the diff of each reply.
- For a pull request from a fork, the maintainer makes the recordings again.

A pull request can also change its own gate. The diff of `evalpin.yaml` and of the score file shows this. The
[trust model](../how-it-works.md#trust-model) has the full list of what a green check does not prove.

## Consequences

Good:

- The comparison needs no network and costs nothing. A reviewer sees each score change in the diff.
- It works for a pull request from a fork, because the base score is in the git history.
- If `check` is a required check, a score file that does not match the recordings cannot merge.

Bad:

- The CI job needs the base branch in the clone. `actions/checkout` gets only one commit by default [5]. The
  job needs `fetch-depth: 0`.
- Two pull requests can have a merge conflict in the score file. If the recordings have no conflict,
  `evalpin record` writes the correct file and makes no call.
- The review of the diff is necessary for the security of the result.

## State on 2026-12-20

- The decision is in the code. The first text named the command `git show` for the base file. The code uses
  other git commands, and it reads all data from one commit.
- Three rules are more strict than in the first text:
  - `origin/<branch>` is only the remote branch. A tag with this name has no effect.
  - A different name with more than one meaning is exit 2.
  - `check` does not let git use the network. A partial clone with a missing file is exit 2.
- `check` also prints a warning for a different number of cases, and a notice for a changed cases file.
- `check` compares the gates and the number of cases with the base score file. The output and the reports
  have a list of what is weaker ([#59](https://github.com/evalpin/evalpin/issues/59)).

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | The action of Langfuse needs a public key and a secret key. The page also shows a baseline file in the repository. | <https://langfuse.com/docs/evaluation/experiments/experiments-ci-cd> | 2026-12-20 |
| 2 | The action of Braintrust needs an API key. It can fail if a score is lower than in a baseline experiment. | <https://docs.braintrust.dev/evaluate/run-in-ci.md> | 2026-12-20 |
| 3 | GitHub sets `GITHUB_BASE_REF` only for the events `pull_request` and `pull_request_target`. | <https://docs.github.com/en/actions/reference/workflows-and-actions/variables> | 2026-12-13 |
| 4 | The cache limit is 10 GB for each repository. | <https://docs.github.com/en/billing/managing-billing-for-your-products/managing-billing-for-github-actions/about-billing-for-github-actions> | 2026-12-13 |
| 5 | `actions/checkout` gets one commit by default. `fetch-depth: 0` gets the full history. | <https://github.com/actions/checkout> | 2026-12-13 |
