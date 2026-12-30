# Changelog

This file lists the changes that a user of evalpin can see. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

A change of `key_version` makes every recording stale. Such a change is always listed here under
**Breaking**, with the steps to record again.

## [Unreleased]

## [0.2.0] - 2026-12-30

The `key_version` is still 1. The recordings and the score file of version 0.1.0 stay valid, and `record`
makes no new call for them. The
[limits](https://github.com/evalpin/evalpin/blob/main/README.md#limits) are in the README.

### Security

- **The CI recipe of 0.1.0 lets a pull request pass the check without a check.** With this recipe, a pull
  request can run its own code in the job before `evalpin check`. The package on PyPI is not affected.
  **An update of evalpin does not correct this. If you copied the recipe, change your own workflow:** add
  the last two lines to each `setup-uv` step, also in the workflow that makes the recordings again.

  ```yaml
  with:
    version: "0.13.15"
    working-directory: ${{ runner.temp }}
    enable-cache: false
  ```

  The advisory [GHSA-4w9x-fm5m-px37](https://github.com/evalpin/evalpin/security/advisories/GHSA-4w9x-fm5m-px37)
  also shows how to find a file on `main` that can start such code, and when to replace the API key. (#263)

### Changed: read this before you upgrade

These changes can cost money or stop a job that passed before:

- **`record` makes a call again after HTTP 429 or a 5xx error (except 501).** The default is 3 times. The
  waits are 2, 4, and 8 seconds. **This can cost money:** an attempt with a 5xx error counts with its
  worst-case cost, because the provider can bill it. All attempts together stay in the spend cap and the
  call cap. The highest possible cost at the start does not include retries. To get the behavior of 0.1.0,
  set `retries: 0` in `live`. (#198)
- **The output of `check` and `record` is new.** A script that reads its lines can break. Use the exit
  code, the line that starts with `result:`, or the new JSON report. `check` now shows up to 60
  characters of wrong and changed replies in the log, the job summary, and the report. (#180, #181, #182,
  #184, #186)
- **The log of GitHub Actions has colors,** also in a pipe. `NO_COLOR=1` gives the plain text. (#181)
- **The Markdown report has a different layout.** Its title with the result is the same. (#183)
- **Files and requests have a size limit.** The config and a prompt template: 1 MiB. A cases file: 16 MiB.
  The messages of one case: 1 MiB. A larger one is exit 2. A recording above 16 MiB is stale. (#214)
- **A config path with a link that leaves the git checkout is exit 2.** Use a file in the checkout. A link
  that stays in the checkout, and a link outside of a checkout, still work for `check`. (#191)
- **`record` does not follow a linked folder in the path of `--config`** if the link is inside the
  checkout. This is exit 2. A pull request could use such a link to write into a different project. Use a
  path with no link. (#162)
- **`--report-md` does not replace a file of the project,** such as the config, a cases file, or a file in
  `.evalpin/`. This is exit 2. Before, the report replaced the file. Use a different path. (#208)
- **A `timeout_s` of more than 2147483 seconds is exit 2,** also for `check`. Before, `record` stopped with
  exit 70. (#162)
- **The reply of a provider must be UTF-8.** Another encoding is exit 5. (#214)
- **A YAML file has a maximum of 64 nested levels.** A deeper one is exit 2. (#231)

### Added

Version 0.1.0 stops with exit 2 if `evalpin.yaml` has one of the new keys or graders. So change the version
in your CI job before you use them, or in the same pull request.

- **A GitHub Action** runs `evalpin check` for a pull request. It installs `uv` and evalpin, and it gets the
  base branch. Pin it to the full commit SHA of a release. The
  [CI recipe](https://github.com/evalpin/evalpin/blob/main/docs/ci-recipe.md#the-github-action) shows how to
  use it. (#200)

New commands and options:

- **`evalpin init`** writes a small example project. It needs no API key and replaces no file. (#210)
- **`record --dry-run`** shows the highest possible cost of a run. It makes no call and writes no file.
  (#190)
- **`record --all`** replaces each recording, also the fresh ones. It makes each call again, and this costs
  money. (#189)
- **`record --prune`** deletes the recordings that no case uses. (#205)
- **`check --write-scores`** writes the score file after a change of a grader or a gate. It makes no call
  and needs no API key. (#233)
- **`check --report-json PATH`** writes the result as JSON for other programs. (#208)
- **`--verbose`** prints the traceback of an error, with no API key. Write it before the command. (#240,
  #253)
- **`live.retries`** sets the number of retries, from 0. (#198)

Graders and gates:

- **The grader `regex`** looks for a pattern in the reply. It runs in a separate process with a time limit.
  (#225, #255)
- **The grader `llm-rubric`:** a second model, the judge, grades each reply with your rubric. `record`
  writes the grades to `.evalpin/`, and `check` reads them with no model call. It was tested with scripted
  replies and a local server, and not with a real model. A judge can be wrong, so do not use it as the only
  gate. (#212, #220, #239)
- **The option `pass_at` of `llm-rubric`:** a grade of this number or higher gives 1, and each other grade
  gives 0. (#250)
- **The limit `max` in a gate:** the gate fails if the score is above it. Use it for a grader that finds
  something bad. (#244)

The output of `check`:

- **`check` compares each reply with the base branch.** It shows the replies that were right and are wrong
  now, also if the gate passes. (#182, #183)
- It shows what makes the gate weaker than on the base branch, in the section "Gate weakened". This has no
  effect on the exit code. (#245)
- It shows the grades of a judge that are different from the base branch, and what changed in a judge.
  (#226, #252)
- If a metric fails over `max_drop`, `check` says when `max_drop` is smaller than the change of one case.
  (#232)

Clearer messages:

- The error for an unknown key shows the nearest valid key. (#187)
- The error for a case id that is there two times shows the first line. (#178)
- A template error in many cases is one line. After HTTP 401 or 403, the message names the variable of the
  API key. The error for a wrong name gives the rule in words. (#236)
- `record` prints a line that starts with `result:`, as `check` does. If there is nothing to record, this
  line says that the recordings are fresh. (#184, #236)

New pages in the docs:

- [Make your first suite](https://github.com/evalpin/evalpin/blob/main/docs/first-suite.md): from an empty
  folder to a gate for your own prompt. The examples for OpenAI use `max_completion_tokens`, because some
  models of OpenAI refuse `max_tokens`. evalpin accepts both names, as in 0.1.0. (#237)
- [Choose a gate](https://github.com/evalpin/evalpin/blob/main/docs/gates.md) and
  [Recordings](https://github.com/evalpin/evalpin/blob/main/docs/recordings.md). (#251)
- [Cost and the spend cap](https://github.com/evalpin/evalpin/blob/main/docs/spend-cap.md): how to see the
  calculated highest cost of a run, and what the cap cannot do. (#248)
- [Write a rubric](https://github.com/evalpin/evalpin/blob/main/docs/write-a-rubric.md): how to write, test,
  and correct a rubric. (#230)
- [Recipes](https://github.com/evalpin/evalpin/blob/main/docs/recipes.md): add a suite, use evalpin next to
  pytest, test a prompt that gets text from a search, and move a test of a prompt from vcrpy. (#242, #254)

### Fixed

- **Windows:** the recordings have the same bytes as on Linux, the report and the job summary work, messages
  print paths with `/`, and the exit code stays correct when a pipe closes. CI tests macOS and Windows too.
  (#192, #201, #206, #213, #215, #218, #224)
- The output and the report cannot hold a GitHub command, such as `##[add-mask]` or `::error::`, from a
  file of a pull request. evalpin prints a backslash in such a text. (#162)
- If the output goes to a full disk, the exit code is 2 and the message names the cause. Before, it was
  exit 70, and the message said that evalpin has a bug. (#162)
- If the TLS certificate of a provider is not valid, the message of `record` says it and gives the reason.
  (#162)
- If a template needs too much memory, the message says it. Before, the message had no cause. (#162)
- A report in the file of the standard output does not delete the text of that file. (#221)
- If a reply cannot be stored, the error says what to do. (#221)
- `record` shows the errors in the templates of all suites in one run. Before, it stopped at the first
  suite. (#204)
- `record` is faster for a suite with thousands of cases, and `check` and `record` read long cases files
  faster. (#207, #241)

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
