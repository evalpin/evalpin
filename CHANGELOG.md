# Changelog

This file lists the changes that a user of evalpin can see. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

A change of `key_version` makes every recording stale. Such a change is always listed here under
**Breaking**, with the steps to record again.

## [Unreleased]

### Fixed

- The output and the report cannot hold a GitHub command, such as `##[add-mask]` or `::error::`, from a
  file of a pull request. evalpin prints a backslash in such a text.
- `record` does not write into a different project if a pull request replaces a folder in the path of
  `--config` by a symbolic link (exit 2).
- A `timeout_s` of more than 2147483 seconds is a config error (exit 2). Before, `record` stopped with
  exit 70.
- If the output goes to a full disk, the exit code is 2 and the message names the cause. Before, it was
  exit 70, and the message said that evalpin has a bug.
- If the TLS certificate of a provider is not valid, the message of `record` says it and gives the reason.
- If a template needs too much memory, the message says it. Before, the message had no cause.

## [0.1.0] - 2026-12-22

The first release. The `key_version` is 1. The
[limits](https://github.com/evalpin/evalpin/blob/main/README.md#limits) are in the README. `record` was
tested with one real provider: the Claude API through its OpenAI-compatible endpoint
([#106](https://github.com/evalpin/evalpin/issues/106)).

### Added

- `evalpin check` replays the committed recordings with no network call and no API key. It fails
  when a recording is stale or missing, or when a score is below `min`. It also fails when the
  score file does not match the recordings. For a stale recording, it shows what changed.
- Gate: `min` is the lowest permitted score, and `max_drop` is the largest permitted drop from the
  score on the base branch. The base branch comes from `--base-ref` or from `GITHUB_BASE_REF`.
  `check` reads it from the local clone only. A partial clone with no such file is an error (exit 2).
- `evalpin record` calls the provider only for stale and missing recordings. Then it writes the
  recordings and the score file.
- Providers: `fake` for scripted replies, and `openai-compatible` for an HTTP API.
- Spend cap for live runs: `live.max_cost_usd` and `--max-cost`. A run whose worst case is above
  the cap makes no call.
- Graders: `exact` (the reply is equal to the expected text) and `contains` (the expected text is in
  the reply).
- The output shows `***` in place of the API key, and `record` does not write a recording that
  holds the key.
- The request key includes the order of the keys inside a param, for example the order of the
  properties in the JSON schema of `response_format`. A model can follow this order. Recordings of
  an earlier commit that have a param with an object are stale. Run `evalpin record` for them.
- `examples/quickstart/`, a small project that needs no API key.
- `check --report-md PATH` writes a Markdown report with a row for each metric and the lists of
  stale, missing, and changed recordings. On GitHub Actions, `check` also adds it to the job summary.
  The report replaces an existing file at `PATH`. If `check` cannot write the file, it exits with 2.
  `check` does not write through a symbolic link that a pull request can add (exit 2).
  A report above 500 KiB is cut, and it says how many items are missing.
- `check` prints notes that help a reviewer. They do not change the exit code. They show a number of
  cases that is different from the base, changed cases files, suites that `--suite` left out, and
  replies that did not end with `stop`. Changed recordings that a case uses come first in the list.
