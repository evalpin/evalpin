# ADR-0001: Python 3.12 or later

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

evalpin is a command-line tool for CI. It must calculate stable hashes, parse YAML and JSON Lines, render
templates, and call HTTP APIs. We assume that most of its users write their LLM applications in Python.

The oldest permitted Python version decides who can install the tool. It also decides how soon the project
must stop the support of a version. CPython 3.11 has support until 2027-10 [1]. CPython 3.12 has
support until 2028-10 [1].

## Decision

1. Write the command line and the library in Python.
2. Set `requires-python = ">=3.12"`.
3. Run the tests on Python 3.12, 3.13, 3.14, and 3.15, on Linux only. The docs say that CI does not test
   macOS and Windows.
4. Show `uvx` and `uv` in the docs. They can install a correct Python version for the user.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| TypeScript on Node | A JavaScript action starts fast [2]. npm also has trusted publishing [3]. | All JSON numbers are doubles, so a stable hash of integers needs more care. Our users can read Python code more easily (assumption). |
| Python 3.11 as the oldest version | More installations on old systems. | Support ends less than a year after this decision [1]. Then the project must change the version early. |
| Python 3.13 or 3.14 as the oldest version | New language features. | Fewer users can install the tool. The design needs none of these features. |
| A Rust or Go binary | Starts fast. One file to install. | No pytest, Jinja, or pydantic. Development is slower for this project. |
| Python and TypeScript together | A fast action and a Python library. | Two toolchains and two sets of tests. More dependencies to review. |

## Consequences

Good:

- One language for the command line and the tests.
- The standard library has `unicodedata`, `hashlib`, `fractions`, and `decimal`. The hash rules and the
  score rules need no other package.

Bad:

- A CI job must install uv and evalpin in each run. This is slower than a JavaScript action.
- A user with Python 3.11 or older must use a tool such as `uvx`.
- The assumption about the users has no direct proof. In a survey of 2025, 57.9% of all respondents used
  Python and 66% used JavaScript [4]. The survey has no separate number for LLM applications.

## State on 2026-12-20

- The decision is in the code. CI runs the unit tests on all four Python versions.
- On 2026-12-13 we did not know if Python 3.15 was available on the runners of GitHub. CI now runs the
  tests on 3.15, with a Python that uv installs or finds.
- Added on 2026-12-27: CI also runs the tests on macOS, with Python 3.13 ([#46](https://github.com/evalpin/evalpin/issues/46)).
- Added on 2026-12-27: CI also runs the tests on Windows Server 2025 ([#73](https://github.com/evalpin/evalpin/issues/73)).
  The unit tests use Python 3.13 and 3.14, and the integration tests use Python 3.13.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | Support of CPython: 3.11 until 2027-10, 3.12 until 2028-10, 3.13 until 2029-10, 3.14 until 2030-10, 3.15 until 2031-10. The first release of 3.15 was on 2026-10-09. | <https://devguide.python.org/versions/> | 2026-12-13 |
| 2 | A JavaScript action runs faster than a Docker action. | <https://docs.github.com/en/actions/sharing-automations/creating-actions/about-custom-actions> | 2026-12-13 |
| 3 | npm has trusted publishing for GitHub Actions. | <https://docs.npmjs.com/trusted-publishers> | 2026-12-13 |
| 4 | Stack Overflow survey 2025: JavaScript 66%, Python 57.9%, TypeScript 43.6%. | <https://survey.stackoverflow.co/2025/technology/> | 2026-12-20 |
