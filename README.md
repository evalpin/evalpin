# evalpin

A pull-request gate for LLM changes. evalpin replays pinned recordings with zero provider calls.
It fails a pull request when a recording is stale or when a score is too low. A score is too low
when it is below your minimum, or when it dropped too much from the base branch. `evalpin check`
needs no API key and no account.

> **Status: early development. There is no release yet.** The package is not on PyPI, and the file
> formats can still change. Read the [limits](#limits) before you use it as a gate.

## How it works

1. You write a prompt, some test cases, and a gate: a minimum score, a maximum drop, or both.
2. `evalpin record` calls the model one time for each case. You commit the recordings and the
   scores in `.evalpin/`.
3. `evalpin check` runs in CI. It compares each recording with the request that your files give
   now, and it calculates the scores again from the recordings. Then it compares the scores with
   the gate and with the base branch. It makes no network call.
4. If you change the prompt, the model, or a case, the recordings are stale. The check fails until
   you run `evalpin record` again and commit the result.

So a reviewer sees each change of a model reply as a diff in the pull request.

## Quickstart

You need `git` and [`uv`](https://docs.astral.sh/uv/). You do not need an API key.

CI tests Linux only. macOS is expected to work, but CI does not test it. Windows is not tested.

### 1. Install from the source

```bash
git clone --depth 1 https://github.com/evalpin/evalpin
uv tool install ./evalpin
```

You can also use `pipx install ./evalpin`. `pipx` needs Python 3.12 or newer.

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
suite qa (4 cases)
  exact-answer 0.7500 >= min 0.7000 PASS
notice: no base ref; only `min` is checked
result: exit 0 OK
```

### 3. Change the prompt

The recordings are now stale, and the check fails.

<!-- ci:quickstart -->
```bash
sed -i.bak 's/Answer briefly/Answer in one word/' prompts/qa.yaml
evalpin check                # exit 3
```

<!-- ci:output -->
```text
suite qa (4 cases)
  no scores, because a recording is stale or missing
STALE qa/q-1: request changed
  changed: messages[0].content
    - Answer briefly.
    + Answer in one word.
...
Run `evalpin record`, then commit the files in .evalpin/.
notice: no base ref; only `min` is checked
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
qa/q-1 completion ok 10 in, 1 out, $0.00
qa/q-2 completion ok 11 in, 1 out, $0.00
qa/q-3 completion ok 14 in, 1 out, $0.00
qa/q-4 completion ok 11 in, 1 out, $0.00
calls: 4, cost: $0.00, tokens: 46 in, 4 out, recordings written: 4
qa/exact-answer 0.7500
suite qa (4 cases)
  exact-answer 0.7500 >= min 0.7000 PASS
notice: no base ref; only `min` is checked
result: exit 0 OK
```

CI runs the commands of steps 2 to 4 from this file on each pull request, and it compares the exit
codes and the output.

## Compare with the base branch

A gate in `evalpin.yaml` has one or two rules:

```yaml
gate:
  min: 0.4        # fail if the score is below 0.4
  max_drop: 0.1   # fail if the score is more than 0.1 below the score on the base branch
```

`max_drop` needs a base branch. In a pull request on GitHub, evalpin reads its name from
`GITHUB_BASE_REF`. On your computer, use `evalpin check --base-ref origin/main`. evalpin reads the
file `.evalpin/scores.json` of that branch with `git`.

In this example, a change of the provider settings made one more reply wrong. The score dropped from
0.75 to 0.50, and the check exits with 1:

```text
suite qa (4 cases)
  exact-answer   0.5000  base 0.7500  delta -0.2500  min 0.4000  max_drop 0.1000  FAIL
    drop 0.2500 > max_drop 0.1000 FAIL
changed recordings (4): .evalpin/recordings/qa/q-1.json, .evalpin/recordings/qa/q-2.json, .evalpin/recordings/qa/q-3.json, .evalpin/recordings/qa/q-4.json
result: exit 1 GATE_FAILED (1 over max_drop)
```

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

In the suite, set `provider: openai`, `model: your-model`, and `params: {max_tokens: 300}`. Then
run `evalpin record`.

- `record` calculates the worst-case cost before the first call. If it is above the cap, `record`
  makes no call and exits with 4.
- With these example prices, a live run of the 4-case example costs about USD 0.001 or less. This
  is a calculation, not a bill. Use the real prices of your provider.
- The cap uses the prices in your config. It cannot include a parameter that a provider bills
  separately. Set a limit in the account of your provider too.
- evalpin sends the key only to `api.openai.com`, `localhost`, and `127.0.0.1`. To permit another
  host, add it to the `EVALPIN_ALLOWED_HOSTS` environment variable.

## Run the check in CI

This job has three steps, and it needs no secret. `fetch-depth: 0` gets the base branch, which
`max_drop` needs. There is no release yet, so the job installs evalpin from a commit of this
repository.

```yaml
name: evalpin
on: pull_request
permissions: {}
jobs:
  check:
    runs-on: ubuntu-latest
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
      - run: uvx --from git+https://github.com/evalpin/evalpin@72bd43bb9cf4b9a033068e9cea67be8aa9f0b795 evalpin check
```

The [CI recipe](docs/ci-recipe.md) has more: the report file, a merge queue, pull requests from forks,
and a workflow that makes new recordings.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | The check passed, or `record` finished. |
| 1 | A score is below `min`, or it dropped more than `max_drop` from the base branch. |
| 2 | The config, a file, or the command line is not correct, or the base branch is not in the clone. |
| 3 | A recording is stale or missing, or the score file does not match the recordings. |
| 4 | `record` stopped at the spend cap or at the call cap. |
| 5 | The provider failed during `record`. |
| 70 | evalpin has a bug. Please open an issue. |

## Limits

- **A pull request can weaken its own gate, and `check` still passes.** It can lower `min`, raise
  `max_drop`, or remove the gate, the grader, or the suite. Read each change of `evalpin.yaml`
  before you merge. A warning for such a change is planned
  ([#59](https://github.com/evalpin/evalpin/issues/59)).
- There are two graders. `exact` compares the full reply with the expected text of the case, and
  `contains` looks for the expected text in the reply. No grader uses a model.
- `record` was tested only with the `fake` provider and with a local test server. It was not tested
  with a real provider yet.
- Recordings have no signature. If a pull request changes the text of a recorded reply, `check`
  finds that only when the scores no longer match the score file. Read each change in `.evalpin/`
  before you merge.
- Recordings hold your prompts and the model replies as plain text. Do not record private data.
- A small number of cases gives a coarse score. With 4 cases, one wrong reply changes the score by
  0.25.

## More

- [Changelog](CHANGELOG.md)
- [Security policy](SECURITY.md)
- License: [Apache-2.0](LICENSE)
