# How evalpin works

This page explains the idea of evalpin, and what a green check proves. It also helps you to set a gate.
The [reference](reference.md) has the exact rules of the config, the files, and the exit codes. The
[CI recipe](ci-recipe.md) has a job for GitHub Actions.
If you did not use evalpin before, start with the [quickstart](../README.md#quickstart).

> **Privacy warning.** A recording holds the full prompt and the full reply of the model as plain text.
> You commit it, and your repository can be public. Do not put secrets or personal data in cases or
> prompts. See [Privacy](#privacy).

- [Terms](#terms)
- [The loop](#the-loop)
- [Why a recording is not an HTTP cassette](#why-a-recording-is-not-an-http-cassette)
- [Trust model](#trust-model)
- [Choose `min` and `max_drop`](#choose-min-and-max_drop)
- [Privacy](#privacy)

## Terms

| Term | Meaning |
|------|---------|
| suite | A named group of cases that share one prompt template, one model, one set of params, and one set of graders. |
| case | One test input: a stable `id`, `vars`, and an optional `expected` value. |
| prompt template | A file that renders to a list of chat messages from the case `vars`. |
| request | The exact provider request for one case: provider, model, params, and rendered messages. |
| key material | The canonical form of a request, without secrets. |
| request key | `sha256:` plus the SHA-256 hex digest of the canonical key material. |
| recording | A file that stores one request key, its key material, and the provider response for one case or for one grade. |
| grader | A function that gives a score from 0 to 1 to one output. |
| deterministic grader | A grader that does not call a model: `exact`, `contains`, and `regex`. |
| judge | A model that grades the replies of a different model with your rubric. The grader `llm-rubric` uses it. |
| grade | The recorded answer of a judge for one reply. |
| replay run | `evalpin check`. It uses only recordings. It never calls a provider. |
| live run | `evalpin record`. It calls providers inside the spend cap and writes recordings. |
| stale recording | A recording whose stored request key is not equal to the request key that evalpin calculates now. |
| missing recording | A case or a grade that has no recording. |
| score file | `.evalpin/scores.json`. It stores the scores that the recordings give. |
| base score | The score file on the base branch of the pull request. |
| gate | The pass or fail decision of `evalpin check`. |
| tolerance | `max_drop`: the largest permitted decrease of a metric relative to the base score. |
| spend cap | `max_cost_usd` for one live run. |
| call cap | `max_calls` for one live run. |

A metric is the score of one grader in one suite. In the config, the key `gate` holds the limits of a
metric. A recording is also stale if a person edited its key
material, or if evalpin cannot read the file. The reference lists [each condition](reference.md#recording).

## The loop

```mermaid
flowchart LR
  A["Change a prompt,<br>a model, or a case"] --> B["evalpin record<br>(calls the model)"]
  B --> C["Commit the recordings<br>and the score file"]
  C --> D["evalpin check in CI<br>(no network call)"]
  D -->|exit 3: stale| B
  D -->|exit 1: the score is too low| A
  D -->|exit 0| E["A person reads the diff<br>and merges"]
```

1. You change a prompt, a model, a parameter, or a case.
2. You run `evalpin record`. It calls the model only for the cases with a stale or missing recording.
   If a suite has a judge, it then calls the judge only for the stale or missing grades.
   Then it writes the score file.
3. You commit the recordings and the score file with your change.
4. `evalpin check` runs in CI. It does these steps with no network call and no API key:
   1. It renders each request from your files and calculates its request key.
   2. It compares the key with the key in the recording. A difference is exit 3, and the output shows the
      changed fields.
   3. It calculates the scores again from the recordings, and compares them with the score file. A
      difference is exit 3.
   4. It compares the scores with `min` and `max`, and with the base score for `max_drop`. A failure is exit 1.
5. A reviewer reads the diff. Each changed model reply is a changed line in a file.

If you forget step 2, the check fails. So nobody merges a changed prompt with old replies by mistake,
while your branch rules require the check.

`check` never calls the model. The same commit and the same base score always give the same result. A new
reply comes only from a live run, and you see it before you commit it.

## Why a recording is not an HTTP cassette

A cassette tool stores the HTTP traffic of your program. Then it replays this traffic when your tests
run the program again. A recording has a different purpose: it is evidence for one case of an evaluation.

| | HTTP cassette | evalpin recording |
|---|---|---|
| Content | Requests and responses with their URLs, headers, and bodies | The [key material](reference.md#key-material), the text of the reply, and the token counts |
| Unit | The traffic of a test | One file for each case, with the case id as its name, and one file for each grade |
| Who makes the request | Your program, when the test runs | evalpin, from the config, the prompt template, and the case |
| A new HTTP header or client version | Can change the file | Changes nothing |
| A changed prompt | The tool finds it when your program sends the request | `check` finds it from the files and shows the difference |
| No matching record | Depends on the tool and its mode. Some modes make a real call. | The check fails. `check` never makes a call. |
| Result | Your test decides | A score, a gate, and a comparison with the base branch |

This has a cost: evalpin does not test the code that calls the model in your program. If your program
changes the prompt after the template, evalpin cannot see that. Use a cassette tool for the HTTP code, and
evalpin for the prompt and the model.

The same limit applies to retrieval. If your prompt contains retrieved text, write this text into the
`vars` of the cases with a script. Then a change of the retrieval makes the recordings stale.

## Trust model

Recordings and the score file are trusted content of your repository, like test fixtures. evalpin finds
mistakes. It does not stop a person who wants to deceive the reviewer.

### What a green check proves

- Each case has a recording, and its request key is the key of the request that your files give now.
- The graders in the config give the scores in the score file, from the committed replies and grades.
- Each score obeys the gate in the config of this commit.
- If the line of a metric has a number after `delta`, the score also obeys `max_drop`.

### What a green check does not prove

- **It does not prove that the model gave the reply.** A recording has no signature. A person can change
  the reply in a recording and then run `evalpin record`. `record` keeps the changed file, because its
  request key is correct. Then it writes the new score, and the check passes.
- **It does not prove that the judge gave the grade.** One different digit in a recording is sufficient to change
  a grade. `check` shows [the grades that are different](reference.md#changed-grades) from the base branch. To
  check them, run `evalpin record --all` in a trusted place.
- **It does not prove that a grade is correct.** A judge is a model, and it can be wrong. A text in a case or in a
  reply can also convince it to give a high grade.
- **It does not prove that the gate is as strict as before.** `check` reads the gate from the pull request.
  A pull request can lower `min`, raise `max_drop` or `max`, or remove a gate, a grader, a suite, or a case.
  It can also make a grader less strict, change an `expected` value, or add easy cases. `check` still
  passes. It shows weaker limits and removed parts in the section
  ["Gate weakened"](reference.md#gate-weakened). A reviewer must read this section.
- **It does not prove that `max_drop` ran.** `max_drop` needs a base score of the same grader. If there is
  none, for example after a new name or a changed option, `check` does not apply it. A notice or a
  warning shows this.
- **It does not prove that the model gives the same reply today.** A provider can change a model behind
  the same name. The request does not change, so the recording stays fresh. Use a model name with a date
  if your provider has one.
- **It does not prove that your cases are good.** A score is only as good as the cases and the
  `expected` values.
- **It does not prove that CI ran the correct check.** A pull request can change the workflow file. It can
  remove the check, or install a different program with the same name.

### What a reviewer must read

Read the diff of these files before you merge. The check cannot do this work.

| File | Look for |
|------|----------|
| `evalpin.yaml` | A lower `min`, a higher `max_drop` or `max`, or a removed gate, grader, or suite. Changed grader options. A changed `base_url`, `api_key_env`, `prices`, or `live`. |
| Cases | Removed cases and changed `expected` values. |
| Prompt templates | The change itself, and text that does not belong there. |
| `.evalpin/recordings/` | Each changed `response.text`. Is it a probable reply of this model to this prompt? In the file of a grade: is the score correct for this reply and this rubric? |
| `.evalpin/scores.json` | A changed `score_e4`, `case_count`, `gate`, or `grader_fingerprint`. |
| `.github/workflows/` | A change of the check, its triggers, or the version of evalpin. |

- The output of `check` lists a maximum of 20 modified recordings. Recordings that a case uses come first.
  For added recordings, it shows only the number in each suite.
  The diff of the pull request has all of them. GitHub hides large diffs, so open each hidden file.
- Read the lines that start with `warning:` and `notice:`. They never change the exit code. They show:
  - each comparison that did not occur
  - a number of cases that is different from the base score file, and each changed cases file
  - removed suites and graders, and the suites that `--suite` left out
  - what changed in a judge, a judge that changed together with the replies, and grades of different models
  - the number of replies with a `finish_reason` that is not `stop`, for example a reply that the output
    limit cut

#### Changes of cases that give no line

In these conditions, `check` does not print `cases file changed`. A different number of cases always gives
a warning, if the base score file has the same grader.

- `evalpin.yaml` names another cases file that the base branch already has. The diff of `evalpin.yaml`
  shows this.
- The path of the cases file goes through a symbolic link outside the folder of `evalpin.yaml`, and the
  pull request changes that link. The diff shows the link.
- The cases are in a git submodule, and the pull request uses a different commit of the submodule. The diff
  shows only the two commit ids. Read the diff of the submodule too.
- git does not track the cases file, for example because a step of the CI job makes it.

### Three controls for recordings

1. The reviewer reads the diff of each reply.
2. A [`CODEOWNERS`](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners)
   file names the maintainer as the owner of `.evalpin/`, `evalpin.yaml`, the cases, the prompts, and
   `.github/`. A branch rule can then require the review of the owner.
3. For a pull request from a fork, the maintainer makes the recordings again. See the next section.

If you are the only maintainer, GitHub does not let you approve your own pull request. So you cannot
require the review of the owner for your own changes. `CODEOWNERS` is then a list of the files that you
must read. The real control is that you read the diff, and that only you can merge.

### Pull requests from forks

`check` needs no secret, so it can run on a pull request from a fork. The contributor has no API key of
yours. If the recordings are stale, the maintainer makes them.

CAUTION: `evalpin record` uses your API key and your money with the config of the contributor. Read the
diff first.

1. Read the full diff, and first `evalpin.yaml`, the prompts, and the cases.
2. Get the branch of the pull request on your computer.
3. Delete each recording that the pull request changed or added. `record` does not call the model for a
   recording with a correct key, so a false reply stays if you do not delete the file.
4. Run `evalpin record --max-cost <USD>`. The flag replaces the spend cap of the config.
5. Read the new replies, and commit the recordings and the score file.

The CI recipe has [the commands for these steps](ci-recipe.md#steps-for-the-maintainer).

Never give the API key to a workflow that runs the code of a fork. Do not use the trigger
`pull_request_target` for this.

These rules of `record` help you:

- It sends the key only to `api.openai.com`, `localhost`, and `127.0.0.1`. Only you can permit another host,
  with the environment variable `EVALPIN_ALLOWED_HOSTS`. The config cannot do it. Add a host only if you
  trust it with your key.
- It has a spend cap and a call cap. The spend cap uses the prices in the config. If a pull request
  changes `prices`, the cap is wrong. It can also raise `max_cost_usd`, so use `--max-cost`.
  Set a limit in the account of your provider too.

The reference has all the rules for [the API key](reference.md#providers) and for
[the caps](reference.md#live).

### Report a security problem

Do not open a public issue. Use the private report that [SECURITY.md](../SECURITY.md) describes. That page
also tells you how to verify a release.

## Choose `min` and `max_drop`

The two rules find different problems:

- `min` is a fixed limit. It needs no base branch.
- `max_drop` limits one pull request. It finds a sudden drop, also when the score is far above `min`.

Use both. Ten pull requests can each make a small drop that `max_drop` permits. Only `min` stops them.

A third rule, `max`, is for a grader that finds something bad. For example, a `regex` grader with `max: 0` fails
if one reply contains a forbidden text.

### The 1/n rule

`exact`, `contains`, and `regex` give 0 or 1 for each case. In a suite with n cases, one changed case moves the score
by 1/n. So a `max_drop` below 1/n fails when only one case becomes wrong. If the gate fails with such a
`max_drop`, `check` says it.

With a `scale` above 2 and no `pass_at`, a judge has more than two possible scores, so its steps are smaller. The reference has
[the size of a step](reference.md#gate-of-a-judge).

To permit k wrong cases more than the base branch, set `max_drop` to k/n. Round it up to 4 decimal
places. A drop that is equal to `max_drop` passes.

### Example with 20 cases

One case is 1/20 = 0.05. On the base branch, 18 of 20 replies are correct, so the base score is 0.9000.
You want to permit one new wrong reply in a pull request, and never less than 16 correct replies. So you
set these values:

```yaml
gate:
  min: 0.8
  max_drop: 0.05
```

<!-- example: gate -->
| Correct replies | Score | Drop | `max_drop: 0.05` | `min: 0.8` | Exit code |
|-----------------|-------|------|------------------|------------|-----------|
| 18 of 20 | 0.9000 | 0.0000 | Pass | Pass | 0 |
| 17 of 20 | 0.8500 | 0.0500 | Pass | Pass | 0 |
| 16 of 20 | 0.8000 | 0.1000 | Fail | Pass | 1 |
| 15 of 20 | 0.7500 | 0.1500 | Fail | Fail | 1 |

Now a pull request with 17 correct replies merges. The base score is then 0.8500, and the next pull request
can go down to 16 correct replies. After that, `min` stops each further drop.

With 7 cases, 1/7 is 0.142857. Round it up, and set `max_drop: 0.1429`.

### Number of cases and noise

- With 4 cases, one reply is 0.25 of the score. That is too coarse for `max_drop`. Use 20 cases or more.
- A score has 4 decimal places, and a half is rounded up. With 20,000 cases or more, one wrong reply can
  give the score 1.0000, and `min: 1.0` passes. Use more than one suite for so many cases.
- `check` is deterministic. The same recordings always give the same score, also with a judge.
- The model is not deterministic. A new recording of the same request can give a different reply, also with
  `temperature: 0`. This noise enters the score when you run `record`.
- A judge is also not deterministic. A new recording of a grade can give different points to the same reply. We did
  not measure this noise.
- To measure the noise, run `evalpin record --all --suite NAME`. It makes each call of the suite again, also the
  calls to a judge. Do this two or three times, and compare the scores. This costs money. If k cases change, a
  `max_drop` below k/n can fail with no real cause.
- Do not raise `max_drop` only to make a check pass. Read the replies that changed first.

## Privacy

- A recording holds the messages, the parameters, the URL of the provider, and the reply. The cases and the
  prompts are also in the repository.
- If a suite has a judge, the provider of the judge gets the last `user` message, the `expected` text, and the reply
  of each case. This can be a second company.
- Do not put secrets, customer data, or personal data in cases or prompts. Use invented data.
- `record` does not write a file that contains your API key. It does not look for other secrets or for
  personal data.
- For a stale recording, `check` prints parts of the old and the new prompt. The CI log of a public
  repository is public too.
- If you delete a file, its content stays in the git history. If you committed a secret, replace the secret
  at its source.
- Before you publish the replies of a model, read the terms of your provider.
