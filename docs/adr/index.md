# Architecture decision records

An architecture decision record (ADR) describes one decision: the problem, the alternatives, the reasons, and the
cost. These records are for contributors, and for users who want to know why evalpin works as it does.

To use evalpin, you do not need these pages. Start with the [README](../../README.md). The exact rules are in the
[reference](../reference.md).

| ADR | Decision |
|-----|----------|
| [0001](ADR-0001-language-and-runtime.md) | Python 3.12 or later |
| [0002](ADR-0002-toolchain-and-quality-gates.md) | uv, hatchling, ruff, mypy, pytest, and hypothesis |
| [0003](ADR-0003-minimal-dependencies.md) | Six runtime dependencies, no provider SDK, no LiteLLM |
| [0004](ADR-0004-check-record-split.md) | `check` uses only recordings, and only `record` calls a provider |
| [0005](ADR-0005-recording-format-and-request-key.md) | One JSON file for each case, with a hash of the request |
| [0006](ADR-0006-base-score-committed-file.md) | The base score comes from a committed file |
| [0007](ADR-0007-scoring-model-and-gate.md) | Exact mean scores, and a gate with `min` and `max_drop` |
| [0008](ADR-0008-spend-cap-for-live-runs.md) | A live run needs a spend cap, and it stops before the cap |
| [0009](ADR-0009-provider-interface.md) | Two providers: `openai-compatible` and `fake` |
| [0010](ADR-0010-github-action-and-release-pinning.md) | A job with three steps first, a GitHub Action later |
| [0011](ADR-0011-license-and-contributions.md) | Apache-2.0 and the Developer Certificate of Origin |
| [0012](ADR-0012-release-and-supply-chain.md) | A tag starts the release, with trusted publishing and attestations |
| [0013](ADR-0013-documentation-tool.md) | Markdown pages now, a Sphinx site later |
| [0014](ADR-0014-terminal-app-as-an-extra.md) | A terminal app as the extra `ui`, with Textual (withdrawn) |

## How to read a record

- We made the decisions 0001 to 0013 on 2026-12-13, before the code. Their copy here is from 2026-12-20, before the
  first release. A later record has its own date.
- We corrected each record where the code is different. The section "State on 2026-12-20" shows the differences and
  the parts that are not complete. We also removed items of project planning that do not explain a decision.
- "Planned" is not a promise. A linked issue shows the current state.
- A number such as [1] refers to the table "Sources" of the same record. The column "Checked" has the date on which
  we read the page. A page can change after this date.
- If a record and the [reference](../reference.md) do not agree, the reference is correct. Please
  [open an issue](https://github.com/evalpin/evalpin/issues).
