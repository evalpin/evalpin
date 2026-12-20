# ADR-0011: License Apache-2.0 and the Developer Certificate of Origin

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

This page gives the reasons of the project. It is not legal advice.

## Context

Companies must be able to use evalpin in their CI, so the project needs an open source license. The terms for
contributors must be simple. The git history must show who submitted each change.

## Decision

1. The license is Apache-2.0. The repository has the files `LICENSE` and `NOTICE`.
2. There is no contributor license agreement (CLA). Section 5 of Apache-2.0 puts each contribution under the same
   license [1].
3. Each commit needs a `Signed-off-by` line for the Developer Certificate of Origin (DCO) 1.1 [2].
4. A script in CI, `scripts/check_dco.sh`, makes sure that the line agrees with the author of the commit. Pull
   requests of two bots are exempt: `dependabot[bot]` and `github-actions[bot]`. The script identifies a bot by the
   author of the pull request, because any person can write a bot email into a commit.
5. The project squashes each pull request. The commit on `main` keeps the messages of all its commits, so the
   `Signed-off-by` lines stay. GitHub also adds the line to a commit that a person makes on the website.
6. The code of conduct is the Contributor Covenant 3.0 [3].

## Alternatives

| License | For | Against |
|---------|-----|---------|
| Apache-2.0 (selected) | An express patent license [1]. DeepEval and Ragas use it too [4, 5]. All direct dependencies have permissive licenses ([ADR-0003](ADR-0003-minimal-dependencies.md)). | Longer than MIT. |
| MIT | Short. promptfoo uses it [6]. | Its text has no express patent license [7]. |
| AGPL-3.0 | A person who changes the program and offers it through a network must offer the source [8]. | Some companies do not permit it (our assumption). |
| Business Source License or Functional Source License | Protection against a competitor. | They are not on the list of OSI licenses [9]. |

| Terms for contributors | For | Against |
|------------------------|-----|---------|
| DCO with a script (selected) | No cost, and no other service gets access. | Each contributor must use `git commit -s`. |
| DCO with a GitHub App | The same record [10]. | An app gets access to the repository. |
| CLA | The project can change the license later. | More work for each contributor. |
| No rule | No work. | The record is weak. |

## Consequences

Good:

- The license has clear patent terms, and contributors sign no separate document.

Bad:

- Another person can offer a service with the code of evalpin. The license permits this.
- The project cannot change the license of contributed code without the consent of the contributors.
- The Free Software Foundation does not consider Apache-2.0 compatible with GPLv2 [11].
- The script runs from the pull request, so a pull request can change it. The maintainer must read each change in
  `scripts/`.
- A person who distributes evalpin must keep the `NOTICE` text [1].
- A recording contains the reply of a model. The user must obey the terms of the provider.

## State on 2026-12-20

- The decision is in use, and `dco` is a required check.
- [CONTRIBUTING.md](../../CONTRIBUTING.md#sign-off-each-commit) shows how to add the line and how to correct a
  commit. The [code of conduct](../../CODE_OF_CONDUCT.md) is in the repository.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | Apache-2.0: section 3 is the patent license, section 4 has the `NOTICE` rule, and section 5 is about contributions. | <https://www.apache.org/licenses/LICENSE-2.0.txt> | 2026-12-13 |
| 2 | The text of the DCO 1.1. | <https://developercertificate.org/> | 2026-12-13 |
| 3 | Contributor Covenant 3.0. Its text has the license CC BY-SA 4.0. | <https://www.contributor-covenant.org/version/3/0/code_of_conduct/> | 2026-12-13 |
| 4 | DeepEval has the Apache-2.0 license. | <https://raw.githubusercontent.com/confident-ai/deepeval/HEAD/LICENSE.md> | 2026-12-13 |
| 5 | Ragas has the Apache-2.0 license. | <https://raw.githubusercontent.com/explodinggradients/ragas/HEAD/LICENSE> | 2026-12-13 |
| 6 | promptfoo has the MIT license. | <https://raw.githubusercontent.com/promptfoo/promptfoo/HEAD/LICENSE> | 2026-12-13 |
| 7 | The MIT text does not contain the word "patent". | <https://opensource.org/license/mit> | 2026-12-20 |
| 8 | AGPL-3.0, section 13. | <https://www.gnu.org/licenses/agpl-3.0.txt> | 2026-12-13 |
| 9 | The license list of the OSI. | <https://opensource.org/licenses> | 2026-12-13 |
| 10 | The DCO app examines each commit of a pull request. | <https://probot.github.io/apps/dco/> | 2026-12-13 |
| 11 | Compatibility of Apache-2.0 with the GPL. | <https://www.apache.org/licenses/GPL-compatibility.html> | 2026-12-13 |
