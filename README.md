<p align="center">
  <img src="https://raw.githubusercontent.com/evalpin/evalpin/main/docs/assets/logo.svg" alt="evalpin logo" width="112">
</p>

<h1 align="center">evalpin</h1>

<p align="center">
  <strong>A pull-request gate for LLM changes.</strong><br>
  Pin the model replies, replay them in CI, and fail the pull request when a score drops.
</p>

<p align="center">
  <a href="https://pypi.org/project/evalpin/"><img src="https://img.shields.io/pypi/v/evalpin.svg" alt="PyPI version"></a>
  <a href="https://pypi.org/project/evalpin/"><img src="https://img.shields.io/pypi/pyversions/evalpin.svg" alt="Supported Python versions"></a>
  <a href="https://github.com/evalpin/evalpin/actions/workflows/ci.yml"><img src="https://github.com/evalpin/evalpin/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status"></a>
  <a href="https://github.com/evalpin/evalpin/blob/main/LICENSE"><img src="https://img.shields.io/github/license/evalpin/evalpin.svg" alt="License: Apache-2.0"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#run-the-check-in-ci">CI setup</a> ·
  <a href="https://github.com/evalpin/evalpin/blob/main/docs/reference.md">Reference</a> ·
  <a href="#limits">Limits</a> ·
  <a href="#contributing">Contributing</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/evalpin/evalpin/main/docs/demo/quickstart.gif" alt="Terminal: evalpin check passes with exit code 0. After a change of the prompt, it fails with exit code 3, because 4 recordings are stale. After evalpin record with the fake provider, it passes again." width="720">
</p>

<p align="center">
  <i>The quickstart: a pass, a fail after a prompt change, and a pass after <code>evalpin record</code>.
  Read the <a href="https://github.com/evalpin/evalpin/blob/main/docs/demo/quickstart.txt">text copy</a>.</i>
</p>

evalpin replays pinned recordings with zero provider calls. It fails a pull request when a recording
is stale or when a score is outside the limits of your gate: below the minimum, above the maximum, or too
far below the score of the base branch. `evalpin check` needs no API key and no account.

> **Status: early development.** The file formats can still change in a 0.x release. Read the
> [limits](#limits) before you use it as a gate.


## Highlights

- **No model calls in CI.** `evalpin check` replays the committed recordings. It needs no network,
  no API key, and no account.
- **Stale recordings fail the check.** A change of the prompt, the model, the parameters, or the
  `vars` of a case makes a recording stale. The check fails until you record again.
- **A gate on the score.** Set a minimum score, a maximum drop from the base branch, or both. If a grader
  finds something bad, set a maximum score.
- **A weaker gate is visible.** If a pull request makes a limit weaker or removes cases, `check` shows it
  at the top of its output.
- **Four graders.** Compare a reply with an expected text or a pattern, or let a second model grade it
  with your rubric. `check` replays the recorded grades, so it calls no model.
- **Model replies in the code review.** Each change of a reply is a diff in the pull request.
- **A spend cap for new recordings.** `record` calculates the worst-case cost before the first call,
  and it stops at your cap.
- **One provider type for many APIs.** Any OpenAI-compatible endpoint works. evalpin sends the key
  only to hosts that you permit.
- **A small CI job.** Three steps and no secret. The [CI recipe](https://github.com/evalpin/evalpin/blob/main/docs/ci-recipe.md)
  covers forks, merge queues, and new recordings.
- **Verifiable releases.** Each release on PyPI comes from GitHub Actions with trusted publishing and
  build provenance.

## How it works

1. You write a prompt, some test cases, and a gate with limits for the score.
2. `evalpin record` calls the model one time for each case. If a second model grades the replies, it
   also calls that model one time for each grade. You commit the recordings and the scores in
   `.evalpin/`.
3. `evalpin check` runs in CI. It compares each recording with the request that your files give
   now, and it calculates the scores again from the recordings. Then it compares the scores with
   the gate and with the base branch. It makes no network call.
4. If you change the prompt, the model, or the `vars` of a case, the recordings are stale. The check
   fails until you run `evalpin record` again and commit the result.

So a reviewer sees each change of a model reply as a diff in the pull request. [How evalpin
works](https://github.com/evalpin/evalpin/blob/main/docs/how-it-works.md) explains what a green
check proves, and what it does not prove.

## Quickstart

You need `git` and [`uv`](https://docs.astral.sh/uv/). You do not need an API key.

CI tests evalpin on Linux, macOS, and Windows Server 2025. The commands below are for bash.

### 1. Install evalpin and get the example

```bash
uv tool install evalpin==0.2.0
git clone --depth 1 --branch v0.2.0 https://github.com/evalpin/evalpin
```

You can also use `pipx install evalpin==0.2.0`. `pipx` needs Python 3.12 or newer. If your shell does
not find the command `evalpin`, run `uv tool update-shell` and open a new terminal.

### 2. Copy the example and check it

The example has 4 cases. Its provider is `fake`, which gives scripted replies. One reply is wrong
on purpose, so the score is 0.75.

<!-- ci:quickstart -->
```bash
cp -r evalpin/examples/quickstart demo
cd demo
evalpin check                # exit 0
```

<!-- ci:output -->
```text
evalpin check  1 suite, 4 cases, no base branch

                        score   needs   min     max_drop
PASS   qa/exact-answer  0.7500  0.7000  0.7000  -

notice: no base ref; `max_drop` is not checked

result: exit 0 OK
```

### 3. Change the prompt

The recordings are now stale, and the check fails. `sed` keeps the old prompt in
`prompts/qa.yaml.bak`. You can delete this file.

<!-- ci:quickstart -->
```bash
sed -i.bak 's/Answer briefly/Answer in one word/' prompts/qa.yaml
evalpin check                # exit 3
```

<!-- ci:output -->
```text
evalpin check  1 suite, 4 cases, no base branch

STALE  all 4 cases of qa: request changed (- in the recording, + now)
       messages[0].content changed
       - Answer briefly.
       + Answer in one word.

not scored: qa. The gate needs a current recording for each case.

notice: no base ref; `max_drop` is not checked

next: Run `evalpin record`, then commit the files in .evalpin/.

result: exit 3 STALE (4 stale, 0 missing)
```

### 4. Record again

`record` calls the provider for the 4 stale cases. The `fake` provider costs nothing.

<!-- ci:quickstart -->
```bash
evalpin record               # exit 0
evalpin check                # exit 0
```

<!-- ci:output -->
```text
evalpin record  4 calls

DONE   qa/q-1  10 in, 1 out  $0.00
DONE   qa/q-2  11 in, 1 out  $0.00
DONE   qa/q-3  14 in, 1 out  $0.00
DONE   qa/q-4  11 in, 1 out  $0.00
total  4 of 4 recordings  46 in, 4 out  $0.00

score  qa/exact-answer  0.7500

next: Run `evalpin check`, then commit the files in .evalpin/.

result: exit 0 OK (4 of 4 recordings written, 4 calls, $0.00)
evalpin check  1 suite, 4 cases, no base branch

                        score   needs   min     max_drop
PASS   qa/exact-answer  0.7500  0.7000  0.7000  -

notice: no base ref; `max_drop` is not checked

result: exit 0 OK
```

CI runs the commands of steps 2 to 4 from this file on each pull request, and it compares the exit
codes and the output.

## Compare with the base branch

A gate in `evalpin.yaml` has one or more of three limits: `min`, `max_drop`, and `max`. This gate has two of them:

```yaml
gate:
  min: 0.4        # fail if the score is below 0.4
  max_drop: 0.1   # fail if the score is more than 0.1 below the score on the base branch
```

The score file also holds the gate. So run `evalpin record` after you change the gate, and commit
the score file. This makes no call to the provider.

`max_drop` needs a base branch. In a pull request on GitHub, evalpin reads its name from
`GITHUB_BASE_REF`. On your computer, use `evalpin check --base-ref origin/main`. evalpin reads the
file `.evalpin/scores.json` of that branch with `git`.

If you use `--base-ref` in CI, write `origin/main`, not `main`. The clone of a CI job can have no
local branch `main`, and then `main` can be the name of a tag.

In this example, a change of the provider settings made one more reply wrong. The score dropped from
0.75 to 0.50, and the check exits with 1:

```text
evalpin check  1 suite, 4 cases, base origin/main

                        score   base    needs   min     max_drop
FAIL   qa/exact-answer  0.5000  0.7500  0.6500  0.4000  0.1000
       over max_drop: dropped 0.2500 from origin/main, the limit is 0.1000
       one case changes this score by up to 0.2500, which is more than max_drop 0.1000
       2 of 4 replies are wrong:
         q-3  expected "green"  got "I do not know."  now wrong
         q-4  expected "Mercury"  got "Venus"

1 reply changed from origin/main: 1 now wrong

notice: recordings changed from the base: 4 modified (qa/q-1, q-2, q-3, q-4)

next: Correct the prompt, the model settings, or a wrong `expected` text. Then run `evalpin record`, and commit the files in .evalpin/.

result: exit 1 GATE_FAILED (1 over max_drop)
```

`needs` is the lowest score that passes: the higher of `min` and the base score minus `max_drop`.
`now wrong` is a reply that was right on the base branch. `check` shows it also when the gate passes.

- A drop that is equal to `max_drop` passes.
- If there is no base branch, or the base branch has no score for this grader, evalpin cannot check
  `max_drop`. It prints a notice or a warning, and `min` still applies.
- If the options of a grader change, the two scores are not comparable. evalpin prints a warning
  and does not check `max_drop`.
- If evalpin cannot find the base branch in the clone, it exits with 2.

## Use a real model

Change the provider in `evalpin.yaml`, and set a spend cap:

```yaml
providers:
  openai:
    type: openai-compatible
    base_url: https://api.openai.com/v1
    api_key_env: OPENAI_API_KEY   # the name of the variable, not the key
    prices:
      your-model:                 # USD for 1 million tokens
        input_per_mtok: 0.10
        output_per_mtok: 0.50

live:
  max_cost_usd: 0.01
```

In the suite, set `provider: openai`, `model: your-model`, and `params: {max_completion_tokens: 2000}`.
Replace `your-model` with the name of a model of your provider, in the suite and in `prices`. Put your
API key in the environment variable `OPENAI_API_KEY`. Then run `evalpin record`.

Some providers know only `max_tokens`. Look in the docs of your provider before the first call: a
provider can ignore a name that it does not know, and then the spend cap does not hold.

- `record` calculates the worst-case cost before the first call. If it is above the cap, `record`
  makes no call and exits with 4.
- With these example prices, a live run of the 4-case example costs less than USD 0.005. This
  is a calculation, not a bill. Use the real prices of your provider.
- The cap uses the prices in your config. It cannot include a parameter that a provider bills
  separately. Set a limit in the account of your provider too.
- evalpin sends the key only to `api.openai.com`, `localhost`, and `127.0.0.1`. To permit another
  host, add it to the `EVALPIN_ALLOWED_HOSTS` environment variable.

## Run the check in CI

Commit `evalpin.yaml`, the prompts, the cases, and `.evalpin/` to your repository. Then copy this
text to `.github/workflows/evalpin.yml`. The job has three steps, and it needs no secret. It runs
`check` in the top folder of the repository. `fetch-depth: 0` gets the base branch, which `max_drop`
needs.

```yaml
name: evalpin
on: pull_request
permissions: {}
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
          fetch-depth: 0
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
        with:
          version: "0.13.15"
          working-directory: ${{ runner.temp }}
          enable-cache: false
      - run: uvx evalpin==0.2.0 check
```

Then make the job `check` a required status check. If not, a person can merge a red pull request.

The job also works for a pull request from a fork: it needs no key, and it makes no recording. For a fork, the
maintainer reads the diff and makes the recordings again
([steps](https://github.com/evalpin/evalpin/blob/main/docs/ci-recipe.md#pull-requests-from-forks)). Never give
your API key to a workflow that runs the code of a fork.

The [CI recipe](https://github.com/evalpin/evalpin/blob/main/docs/ci-recipe.md) has more: this
job as a GitHub Action, a config in a subfolder, the report file, a merge queue, and a workflow that
makes new recordings.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | The check passed, or `record` finished. |
| 1 | A score is below `min` or above `max`, or it dropped more than `max_drop` from the base branch. |
| 2 | The config, a file, or the command line is not correct, or the base branch is not in the clone. |
| 3 | A recording is stale or missing, or the score file does not match the recordings. |
| 4 | `record` stopped at the spend cap or at the call cap. |
| 5 | The provider failed during `record`. |
| 70 | evalpin has a bug. Please open an issue. |

## Limits

- **A pull request can weaken its own gate, and `check` still passes.** It can lower `min`, raise
  `max_drop` or `max`, or remove a limit, a grader, a suite, or cases. `check` shows these changes in the section
  [Gate weakened](https://github.com/evalpin/evalpin/blob/main/docs/reference.md#gate-weakened). The
  section does not change the exit code, so a reviewer must read it. Read also each change of
  `evalpin.yaml`, because the section does not show each way to a better score.
- **A pull request can make its cases easier, and `check` still passes.** It can delete a case,
  change an `expected` value, or add easy cases. Then the score goes up. `check` compares the cases
  with the base branch. If a pull request removes two of the four cases of the example, the output has
  these lines. They do not change the exit code:

  ```text
  Gate weakened from origin/main: 1 change
         qa: 2 of 4 cases are removed: q-3, q-4
         A reviewer must accept this. It has no effect on the exit code.

  notice: cases file changed: cases/qa.jsonl
  ```

  If a pull request adds cases and the number is different, there is also a line such as
  `warning: qa/exact-answer: the number of cases changed: base 4, now 5`. A changed `expected` value
  gives only the notice. Read the diff of the cases before you merge.
  [Some changes give no such line](https://github.com/evalpin/evalpin/blob/main/docs/how-it-works.md#changes-of-cases-that-give-no-line).
- Three graders use no model. `exact` compares the full reply with the expected text of the case,
  `contains` looks for the expected text in the reply, and `regex` looks for a pattern. They can measure
  only simple replies.
- The grader [`llm-rubric`](https://github.com/evalpin/evalpin/blob/main/docs/reference.md#llm-rubric) asks a
  second model, the judge, to grade each reply with your rubric. Do not use it as the only gate:
  - It was tested with only one real model, a small local one
    ([`qwen2.5:1.5b-instruct`](https://github.com/evalpin/evalpin/blob/main/docs/ollama.md#a-small-model-as-the-judge),
    2026-12-30). We set the grades of 9 replies before the test: 5 grades of the model were correct, and the 4 wrong
    ones were too high. 2 of 3 replies that try to influence the judge got the best grade. Nine replies are too few to
    judge a model, and a strong model was not tested.
  - A judge can be wrong. A text in a case or in a reply can convince it to give a high grade.
  - A grade is one digit in a file. `check` shows the grades that are different from the base branch,
    but it cannot know if a person edited them.
  - The texts of your cases and the replies go to the provider of the judge.
- `record` was tested with one real provider: the Claude API (`claude-opus-5-6`) through its
  OpenAI-compatible endpoint, with `EVALPIN_ALLOWED_HOSTS=api.anthropic.com`. The spend cap, the call
  cap, the cost, and a wrong key gave the expected results. It was not tested with the API of OpenAI.
- Recordings have no signature. If a pull request changes the text of a recorded reply, `check`
  finds that only when the scores no longer match the score file. Read each change in `.evalpin/`
  before you merge.
- The spend cap needs a provider that obeys the output limit in `params`. If a provider
  ignores it, one call can cost more than the cap. The number of input tokens is an assumption too.
- Recordings hold your prompts and the model replies as plain text. Do not record private data.
- A small number of cases gives a coarse score. With 4 cases, one wrong reply changes the score by
  0.25.
- A score has 4 decimal places. In a suite with 20,000 cases or more, one wrong reply can give the
  score 1.0000, and `min: 1.0` passes.

## Alternatives and when to use them

Recording and replaying model calls is not a new idea, and one of these tools can be better for you.
evalpin fits if your prompts are in files and each test case is one call to your model. A comparison of
texts or a grade from a second model must be sufficient for you. Its check needs no key and no account.

Each fact below comes from the linked page. Tools change, so read the page before you decide. If a
fact is wrong, please [open an issue](https://github.com/evalpin/evalpin/issues).

### vcrpy

[vcrpy](https://github.com/kevin1024/vcrpy) records the HTTP calls of Python code and replays them in
tests. In the [record mode `none`](https://vcrpy.readthedocs.io/en/latest/usage.html#record-modes), it
makes no new HTTP request. By default, it
[does not compare the request body](https://vcrpy.readthedocs.io/en/latest/configuration.html#request-matching).

We tried this with vcrpy 9.4.2. A request with a changed prompt got the old reply. With `body` in
`match_on`, it got an error. (Checked on 2026-12-17.)

**Use vcrpy instead when** you test the Python code that makes the HTTP calls, for example an agent
that makes many calls for one task.

### Your own gate

A test that reads committed replies and compares a score with a minimum can be a short script.

**Use your own gate instead when** it already works, or when one minimum score is sufficient. evalpin
adds the parts that need more work: the reason why a recording is stale, the comparison with the base
branch, and a spend cap for new recordings.

### promptfoo

[promptfoo](https://github.com/promptfoo/promptfoo) compares prompts and models side by side. It has
[many providers](https://www.promptfoo.dev/docs/providers/),
[many types of checks](https://www.promptfoo.dev/docs/configuration/expected-outputs/) (some use a
model), a [web viewer](https://www.promptfoo.dev/docs/usage/web-ui/), and
[red teaming](https://www.promptfoo.dev/docs/red-team/). It can also
[check saved outputs](https://www.promptfoo.dev/docs/providers/echo/) with no external API call.

Its [GitHub Action](https://github.com/promptfoo/promptfoo-action) can fail below a pass percentage.
The action evaluates the current checkout and does not run separate evaluations of the base and the
head. The [cache](https://www.promptfoo.dev/docs/configuration/caching/) keeps replies for 14 days by
default. That page describes no mode that fails if a reply is not in the cache. (Checked on
2026-12-17.)

**Use promptfoo instead when** you want to compare models, to use many types of checks, or to do red
teaming.

### Langfuse

[Langfuse](https://github.com/langfuse/langfuse) is an open-source platform for observability and
evaluation. Its [GitHub Action](https://langfuse.com/docs/evaluation/experiments/experiments-ci-cd)
runs your experiment script, can comment on the pull request, and fails the job when the script reports
a regression. The same page shows how to compare with an approved baseline file in your repository. The
action needs the keys of a Langfuse instance. You can use the cloud, or host the core features yourself
[for free](https://langfuse.com/pricing-self-host). (Checked on 2026-12-17.)

**Use Langfuse instead when** you already use it, or when you want evaluations and observability on
one platform. Use it also when the test must run your complete application.

### Braintrust

[Braintrust](https://www.braintrust.dev/pricing) is a platform for evaluations and traces, and it has a
plan for USD 0 per month. Its [GitHub Action](https://docs.braintrust.dev/evaluate/run-in-ci) runs your
evaluations and comments on the pull request. With `fail_on_regression: true`, it fails if a score is
worse than in a baseline experiment. The action needs a Braintrust API key. By default, it
[sends model calls through a proxy](https://github.com/braintrustdata/eval-action/blob/main/action.yml)
that caches repeated calls. (Checked on 2026-12-17.)

**Use Braintrust instead when** you already use it, or when you want to compare experiments on a
platform. Use it also when you write your evaluations in TypeScript or Go.

## Documentation

- [Make your first suite](https://github.com/evalpin/evalpin/blob/main/docs/first-suite.md): from an
  empty folder to a gate for your own prompt
- [Check your first pull request](https://github.com/evalpin/evalpin/blob/main/docs/first-pull-request.md):
  add the GitHub Action, and see a red and a green check, with no API key
- [Use the terminal app](https://github.com/evalpin/evalpin/blob/main/docs/terminal-app.md): see each reply that
  needs a look. No release has the app yet
- [How evalpin works](https://github.com/evalpin/evalpin/blob/main/docs/how-it-works.md): the terms,
  the trust model, and privacy
- [Recordings](https://github.com/evalpin/evalpin/blob/main/docs/recordings.md): when a recording is
  fresh, stale, or missing, and what is in it
- [Choose a gate](https://github.com/evalpin/evalpin/blob/main/docs/gates.md): the limits `min`,
  `max_drop`, and `max`, the base score, and what to do if a gate fails
- [Cost and the spend cap](https://github.com/evalpin/evalpin/blob/main/docs/spend-cap.md): see the
  calculated highest cost before a run, and what the cap cannot do
- [Test a local model with Ollama](https://github.com/evalpin/evalpin/blob/main/docs/ollama.md): record the
  replies of a model on your computer, with no cost for a call
- [Write a rubric](https://github.com/evalpin/evalpin/blob/main/docs/write-a-rubric.md): grade replies
  with a second model
- [Recipes](https://github.com/evalpin/evalpin/blob/main/docs/recipes.md): add a suite, use evalpin next
  to pytest, and test a prompt that gets text from a search
- [Reference](https://github.com/evalpin/evalpin/blob/main/docs/reference.md): the config, the
  files, the exit codes, and the request key
- [CI recipe](https://github.com/evalpin/evalpin/blob/main/docs/ci-recipe.md): GitHub Actions,
  forks, and new recordings
- [If a release is bad](https://github.com/evalpin/evalpin/blob/main/docs/bad-release.md): how you see
  it, what you change, and how the maintainer takes back a release
- [Changelog](https://github.com/evalpin/evalpin/blob/main/CHANGELOG.md)

## Contributing

Contributions are welcome. Read the [contributing guide](https://github.com/evalpin/evalpin/blob/main/CONTRIBUTING.md)
before you open a pull request. Each commit needs a `Signed-off-by` line.

- Start with an issue that has the label
  [good first issue](https://github.com/evalpin/evalpin/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22).
- Ask questions and share ideas in [Discussions](https://github.com/evalpin/evalpin/discussions).
- Report a security problem as the [security policy](https://github.com/evalpin/evalpin/blob/main/SECURITY.md)
  says. Do not open a public issue for it.
- [GOVERNANCE.md](https://github.com/evalpin/evalpin/blob/main/GOVERNANCE.md) tells you who decides, and what occurs if
  the maintainer stops.
- All people in the project follow the [code of conduct](https://github.com/evalpin/evalpin/blob/main/CODE_OF_CONDUCT.md).

## License

evalpin is licensed under the [Apache License 2.0](https://github.com/evalpin/evalpin/blob/main/LICENSE).
