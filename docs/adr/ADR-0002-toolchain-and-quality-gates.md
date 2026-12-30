# ADR-0002: Toolchain and quality gates

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

A tool that decides if a pull request can merge must have good tests of its own. The toolchain must be fast
and must need little set-up, because one person maintains the project.

The tools must also support three rules of the design:

- No test can give a different result in a second run.
- Fixed examples protect the hash rules ([ADR-0005](ADR-0005-recording-format-and-request-key.md)).
- `evalpin check` cannot reach a provider ([ADR-0004](ADR-0004-check-record-split.md)).

## Decision

| Need | Tool | Note |
|------|------|------|
| Environments and lock file | uv, with a committed `uv.lock` | uv has a 0.x version, so CI pins it [1]. |
| Build backend | hatchling | `pyproject.toml` pins the exact version, because `uv.lock` does not contain it [2]. |
| Lint and format | ruff | The rule `TID251` also bans network modules and `subprocess` in the package [3]. |
| Types | mypy in strict mode | [4] |
| Tests | pytest and coverage.py | [5, 6] |
| Property tests | hypothesis with `derandomize=True` | The same input gives the same tests in each run [7]. |
| Mutation tests | mutmut, one time each week | Not for each pull request [8]. |

These checks must pass before a merge:

- format, lint, and types
- the tests on all Python versions, with a minimum of 90% test coverage on one version
- the fixed examples of the request key
- the isolation tests of `check`
- the lock file

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| Poetry or pip-tools | Many people know them. | uv does the same work with one tool. |
| `uv_build` as the build backend | Fewer parts. | Only for pure Python. Its docs say to set an upper limit for the version [9]. |
| pyright | Many projects use it. MIT license [10]. | It needs Node in the development tools. |
| ty | Fast. Version 1.0 is from 2026-12-01 [11]. | It was less than two weeks old at the time of this decision. We can add it later as a second check. |
| cosmic-ray for mutation tests | Same purpose [12]. | It needs more set-up than mutmut (our opinion). |
| Mutation tests for each pull request | Shows weak tests earlier. | Slow. |

## Consequences

Good:

- CI is fast, and each developer gets the same tools from the lock file.
- Lint rules enforce a part of the architecture on each commit.
- hypothesis finds unusual inputs for the canonical JSON and for the rounding.

Bad:

- uv can change its behavior before 1.0. The pin and the Dependabot updates reduce this risk.
- mutmut has the status Beta [8]. A failure of this tool must not block a release.
- Strict types need more work for each function.
- hypothesis has the license MPL-2.0 [7]. It is only a development tool, and the package does not contain it.

## State on 2026-12-20

- All tools of the table are in use, except mutmut. The weekly mutation tests are planned
  ([#77](https://github.com/evalpin/evalpin/issues/77)).
  Added on 2026-12-27: a weekly job runs mutmut on the modules that decide the key, the score, and the exit code. It
  makes a report and does not block a merge.
- Added on 2026-12-26: a benchmark job measures the time of `check` each week. It does not block a merge
  ([#78](https://github.com/evalpin/evalpin/issues/78)). Added on 2026-12-27: the job also measures 10,000 cases, and it
  fails if they need 10 times the time of 1,000 cases or more ([#85](https://github.com/evalpin/evalpin/issues/85)).
- The plan was to run the fixed examples of the request key on three operating systems.
  Added on 2026-12-27: CI runs them on Linux, macOS ([#46](https://github.com/evalpin/evalpin/issues/46)), and Windows ([#73](https://github.com/evalpin/evalpin/issues/73)).
- The first text of this record named the ruff rule `BLE001`. The project does not use this rule. The ruff
  rule `E722` bans a bare `except`.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | uv 0.13.15 is from 2026-12-12. | <https://pypi.org/pypi/uv/json> | 2026-12-13 |
| 2 | hatchling 1.33.0 is from 2026-10-28. MIT license. | <https://pypi.org/pypi/hatchling/json> | 2026-12-13 |
| 3 | ruff 0.17.7 is from 2026-12-10. MIT license. | <https://pypi.org/pypi/ruff/json> | 2026-12-13 |
| 4 | mypy 2.4.1 is from 2026-10-28. MIT license. | <https://pypi.org/pypi/mypy/json> | 2026-12-13 |
| 5 | pytest 9.2.0 is from 2026-10-27. MIT license. | <https://pypi.org/pypi/pytest/json> | 2026-12-13 |
| 6 | coverage.py 7.18.0 is from 2026-11-29. Apache-2.0 license. | <https://pypi.org/pypi/coverage/json> | 2026-12-13 |
| 7 | hypothesis 6.173.2 is from 2026-12-11. MPL-2.0 license. | <https://pypi.org/pypi/hypothesis/json> | 2026-12-13 |
| 8 | mutmut 3.10.0 is from 2026-12-02. Status Beta. | <https://pypi.org/pypi/mutmut/json> | 2026-12-13 |
| 9 | `uv_build` builds only pure Python, and its docs show an upper limit for the version. | <https://docs.astral.sh/uv/concepts/build-backend/> | 2026-12-13 |
| 10 | pyright 1.1.414 is from 2026-09-10. MIT license. | <https://pypi.org/pypi/pyright/json> | 2026-12-13 |
| 11 | The page is the announcement of the Beta from 2025-12-16. A later note on it gives 2026-12-01 as the date of ty 1.0. | <https://astral.sh/blog/ty> | 2026-12-20 |
| 12 | cosmic-ray 8.9.0 is from 2026-11-10. Status Beta. | <https://pypi.org/pypi/cosmic-ray/json> | 2026-12-13 |
