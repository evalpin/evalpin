# ADR-0004: Separate commands for `check` and `record`

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

evalpin promises that its check in CI needs no API key and calls no provider. A live call costs money. A
mistake in a CI file must never cause a cost.

Other tools use a cache for this. The caches of promptfoo, Ragas, and Inspect AI call the model if the cache
has no entry [1, 2, 3]. We found no replay-only mode in the docs of these caches. vcrpy has four record
modes. Its default mode `once` makes a real request if there is no cassette file [4].

CI must also show the difference between "we have no result" and "the result is worse". One failure code
hides this difference.

## Decision

1. Use two commands: `check` and `record`.
2. `check` uses only recordings. No code of `check` can reach a provider.
3. `record` is the only command that calls a provider. It calls only for a stale or missing recording, and it
   needs a spend cap for a real provider ([ADR-0008](ADR-0008-spend-cap-for-live-runs.md)).
4. A CI job for pull requests runs only `check`.
5. Use these exit codes:

   | Code | Meaning |
   |------|---------|
   | 0 | No problem |
   | 1 | A score fails the gate |
   | 2 | The user can correct the problem, for example in the config |
   | 3 | A recording is stale or missing, or the score file does not match |
   | 4 | The spend cap or the call cap stopped the run |
   | 5 | A provider call failed |
   | 70 | evalpin has a bug |

6. If more than one condition occurs, use the first code of this order: 2, 70, 5, 4, 3, 1, 0. One function
   selects the code.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| One command `run` with a flag `--live` | Fewer commands. | One mistake in a CI file can cause a cost. |
| A flag `check --record` | The code is in one place. | Then `check` can reach a provider, and the promise is lost. |
| A mode from the environment variable `CI` | No flag is necessary. | The behavior is hidden, and CI is different from a local run. |
| Only the exit codes 0 and 1 | Simple. | CI cannot show if a recording is stale or if a score is worse. |

## Consequences

Good:

- A reviewer can verify that `check` makes no call. A lint rule and two types of tests support this: tests of the
  imports, and a test that runs the real command and fails on each use of a socket.
- The exit code tells the user what to do. For code 3, the answer is `evalpin record`.
- Code 2 is also the code of click and typer for a wrong command line.

Bad:

- The two commands share much code, so a change can have an effect on both.
- A user must learn two commands.

## State on 2026-12-20

- The decision is in the code. The reference has [the full list of causes](../reference.md#exit-codes).
- Ctrl-C gives exit code 130. The first text had no code for it.
- `record` writes the score file only if one of its compared values changes. The first text said that
  `record` always writes the file.
- The option `check --write-scores` ([#90](https://github.com/evalpin/evalpin/issues/90)) is planned.
- Added on 2026-12-26: `record --all` ([#103](https://github.com/evalpin/evalpin/issues/103)) makes a call for each
  case, also for the cases with a fresh recording.
- Added on 2026-12-27: `init` ([#62](https://github.com/evalpin/evalpin/issues/62)) writes a small example project.
  The first text had this command too. It makes no call and replaces no file.
- Added on 2026-12-30: `evalpin ui` shows the result of `check` in a terminal app. It makes no call and changes no
  file. The plan is that a person can later start a run from the app. That run will use the code of `record`
  ([ADR-0014](ADR-0014-terminal-app-as-an-extra.md)). The code of `check` still cannot reach a provider.
- Added later on 2026-12-30: `evalpin ui` can start a run now, after the answer `y` to a question. It uses the code of
  `record`.
- Added on 2027-01-02: we removed `evalpin ui` before a release had it. Only the command `record` calls a provider.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | promptfoo keeps replies in a cache for 14 days by default. The page describes no replay-only mode. We did not search the source code. | <https://www.promptfoo.dev/docs/configuration/caching/> | 2026-12-17 |
| 2 | Ragas calls the model if its cache has no entry. | <https://docs.ragas.io/en/stable/howtos/customizations/_caching/> | 2026-12-13 |
| 3 | Inspect AI calls the provider if its cache has no entry. | <https://inspect.aisi.org.uk/caching.html> | 2026-12-13 |
| 4 | vcrpy has the modes `once`, `new_episodes`, `none`, and `all`. `once` is the default. | <https://vcrpy.readthedocs.io/en/latest/usage.html> | 2026-12-13 |
