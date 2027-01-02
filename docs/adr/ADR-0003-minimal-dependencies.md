# ADR-0003: Few dependencies, no provider SDK, no LiteLLM

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

Each dependency adds work for reviews and a risk for the supply chain. In March 2026, the versions 1.82.7 and
1.82.8 of LiteLLM on PyPI contained code that steals credentials [1]. `evalpin record` reads the API key of a
provider, so a malicious dependency is a direct danger.

The first version needs only one type of HTTP request: chat completions, with a `base_url` that the user
sets. This is a request of the OpenAI API, and a local Ollama accepts it too [2].

## Decision

1. Use six direct runtime dependencies: typer, pydantic, PyYAML, Jinja2, httpx, and rich.
2. Use no SDK of a provider, and no LiteLLM.
3. Parse YAML only with a safe loader. The loader also refuses duplicate keys, anchors, aliases, and tags.
4. Render templates with `ImmutableSandboxedEnvironment` and `StrictUndefined` of Jinja2. The environment has
   no loader, so a template cannot read other files.
5. Remove the Jinja filter `random` and the globals `lipsum`, `cycler`, and `joiner`. A template must give the
   same text in each run.
6. Treat templates as trusted content of the repository. The Jinja docs say that the sandbox alone is not a
   solution for perfect security [3].
7. Import httpx in one module only: `providers/openai_compat.py`. A lint rule and a test enforce this.
8. Write a decision record before you add a runtime dependency.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| LiteLLM | Many providers behind one API. | The malicious releases of March 2026 [1]. The first version needs only one type of request. |
| The SDKs of OpenAI and Anthropic | Clients with types. | Two more sets of dependencies. One HTTP client is sufficient. |
| `urllib` of the standard library | No dependency. | More code for timeouts and errors. httpx also has a `MockTransport` for tests. |
| click without typer | One dependency less. | More code for the help and the types. typer uses click. |
| ruamel.yaml | It keeps the comments when it writes a file. | evalpin does not change the YAML files of the user. |
| `str.format` in place of Jinja2 | No sandbox is necessary. | No loops and no conditions in a prompt. |

## Consequences

Good:

- The list of dependencies is short, and each direct dependency has a permissive license [4 to 9].
- The request key contains no version of an SDK. So an upgrade does not make recordings stale.

Bad:

- evalpin must contain its own HTTP code and its own error handling.
- httpx and typer have the status Beta on PyPI [7, 4]. The lock file and CI show a change that breaks evalpin.
- The last release of Jinja2 is from 2025-03-05 [6]. A security fix can come late. If there is no fix, we pin
  the version, read the advisory, and patch our copy until a release has the fix.
- A user of a provider with a different API needs a gateway that accepts OpenAI requests
  ([ADR-0009](ADR-0009-provider-interface.md)).

## State on 2026-12-20

- The six dependencies are the same.
- The environment has more protection than the first text asked for. A template cannot print a Python object
  such as a function, because its text contains a memory address that changes in each run.
- The first text asked for a test that compares all Jinja names with a list. This test does not exist. A
  different test renders the same templates in two processes and compares the results.
- Added on 2026-12-26: `record` has retries ([#94](https://github.com/evalpin/evalpin/issues/94)). They are a small
  loop in evalpin, with no new dependency.
- Added on 2026-12-30: the command `evalpin ui` needs Textual. Textual is not a runtime dependency: it is in the
  extra `ui`, so the six dependencies of a normal installation are the same ([ADR-0014](ADR-0014-terminal-app-as-an-extra.md)).
- Added on 2027-01-02: we removed `evalpin ui` and the extra `ui` before a release had them.
- evalpin has no size limits for YAML files and templates. They are planned
  ([#101](https://github.com/evalpin/evalpin/issues/101),
  [#105](https://github.com/evalpin/evalpin/issues/105)).

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | LiteLLM 1.82.7 and 1.82.8 contained code that steals credentials. They were on PyPI on 2026-03-24. | <https://docs.litellm.ai/blog/security-update-march-2026> | 2026-12-13 |
| 2 | Ollama supports `/v1/chat/completions` at `http://localhost:11434/v1/`. | <https://docs.ollama.com/api/openai-compatibility> | 2026-12-13 |
| 3 | "The sandbox alone is not a solution for perfect security." | <https://jinja.palletsprojects.com/en/stable/sandbox/> | 2026-12-13 |
| 4 | typer 0.29.3: MIT license, status Beta. | <https://pypi.org/pypi/typer/json> | 2026-12-13 |
| 5 | pydantic 2.14.4: MIT license. | <https://pypi.org/pypi/pydantic/json> | 2026-12-13 |
| 6 | Jinja2 3.1.6: BSD license, release on 2025-03-05. | <https://pypi.org/pypi/Jinja2/json> | 2026-12-13 |
| 7 | httpx 0.29.0: BSD-3-Clause license, status Beta. | <https://pypi.org/pypi/httpx/json> | 2026-12-13 |
| 8 | PyYAML 6.0.4: MIT license. | <https://pypi.org/pypi/PyYAML/json> | 2026-12-13 |
| 9 | rich 15.0.0: MIT license. | <https://pypi.org/pypi/rich/json> | 2026-12-13 |
