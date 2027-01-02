# Recordings

A recording is the stored reply of a model for one case, or the stored answer of a judge for one reply. `evalpin record`
writes it, and you commit it. Then `evalpin check` needs no model and no API key. This page explains when a recording is
fresh, stale, or missing. The exact rules are in the [reference](reference.md#recording). CI runs the examples of this
page.

> **Privacy warning.** A recording holds the full prompt and the full reply of the model as plain text. See
> [Privacy](#privacy).

> This page needs evalpin 0.2.0 or newer. `evalpin --version` shows your version.

## What is in a recording

Each case has one file, `.evalpin/recordings/<suite>/<case id>.json`. These are its important parts:

| Part | Content |
|------|---------|
| `key_material` | The request: the provider, the model, the parameters, and the messages |
| `request_key` | A SHA-256 number of the key material |
| `response` | The text of the reply, and why the model stopped |
| `usage` and `cost_usd` | The number of tokens, and the cost of the call |

The file has no date, and it does not contain your API key.

## The request key

The request key answers one question: is this reply the answer to the request that your files give now? `check` renders
the prompt of each case, calculates the key of this request, and compares it with the key in the file. It needs no
network for this.

So a recording depends on the request, and not on the form of your files. A comment in the prompt file changes
nothing, but one different word in a message changes the key. A [grader](reference.md#graders) is not a part of the
request. After a change of a grader, evalpin calculates the score again from the same replies.

The rows of this table show one change each. The example is the project that `evalpin init` writes, with 4 cases:

<!-- example: changes -->
| Change | Recordings | What to run |
|--------|------------|-------------|
| A word in the prompt | 4 stale | `evalpin record` |
| The model | 4 stale | `evalpin record` |
| A parameter in `params` | 4 stale | `evalpin record` |
| A value in the `vars` of one case that the prompt uses | 1 stale | `evalpin record` |
| A new case | 1 missing | `evalpin record` |
| A new `id` for a case | 1 missing | `evalpin record --prune` |
| A new name for the suite | 4 missing | `evalpin record --prune` |
| The `expected` text of a case | All fresh | `evalpin check --write-scores` |
| The type of the grader, for example `exact` to `contains` | All fresh | `evalpin check --write-scores` |
| A limit in the gate | All fresh | `evalpin check --write-scores` |
| The order of the cases | All fresh | Nothing |
| A comment in the prompt file | All fresh | Nothing |

After a new `id` or a new name, the old file has no case. `--prune` deletes such
[orphan recordings](reference.md#orphan-recordings).

A new judge is different: its grades are missing, and `evalpin record` must make them. The grades of a
[judge](reference.md#llm-rubric) have their own files and their own keys. The request to a judge contains the rubric,
the last `user` message, the `expected` text, and the reply. So with a judge, a change of the rubric or of an
`expected` text makes grades stale, and the replies stay fresh.

## Fresh, stale, and missing

| State | Meaning | `check` |
|-------|---------|---------|
| Fresh | The key in the file is the key of the request now | It uses the reply |
| Stale | The file belongs to a different request, a person edited its request, or evalpin cannot read it | Exit 3 |
| Missing | There is no file | Exit 3 |

A symbolic link in the place of a recording is exit 2.

A suite with a stale or missing recording gets no score. An old reply can be wrong for the new prompt, so a score from
it proves nothing.

For example, change "Answer briefly." to "Answer in one word." in `prompts/qa.yaml`, and add this case to
`cases/qa.jsonl`:

<!-- lines: case -->
```json
{"id": "q-5", "vars": {"question": "What is the name of the capital of France?"}, "expected": "Paris"}
```

Then `evalpin check` stops with exit 3 and shows the reason:

<!-- output: stale -->
```text
  stale    qa/q-1, q-2, q-3, q-4
           The request changed. - is in the recording, + is now.

           messages[0].content
           - Answer briefly.
           + Answer in one word.

  new      qa/q-5
           There is no recording.
```

`evalpin record` calls the model for the stale and missing recordings only. It does not call it for a fresh one, so a
second run costs nothing. To replace fresh recordings too, for example because the provider changed the model, use
`evalpin record --all`.

A fresh recording does not prove that the model gives the same reply today, or that a person did not change the reply.
See [what a green check does not prove](how-it-works.md#what-a-green-check-does-not-prove).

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

The same limit applies to retrieval, and the next section shows what to do.

## Retrieved text in a prompt

evalpin does not run your search. If your prompt contains retrieved text, write this text into the `vars` of the cases
with a script. This one is for a function `search` of your project:

<!-- file: add_context.py -->
```python
import json
from pathlib import Path

from my_search import search

cases = Path("cases/qa.jsonl")
lines = []
for line in cases.read_text(encoding="utf-8").split("\n"):
    if line.strip():
        case = json.loads(line)
        case["vars"]["context"] = search(case["vars"]["question"])
        lines.append(json.dumps(case, ensure_ascii=False) + "\n")
cases.write_text("".join(lines), encoding="utf-8", newline="\n")
```

Use `{{ context }}` in the prompt template. After each change of the search or of the documents, run the script, and
then `evalpin record`.

**`check` cannot see that you forgot the script.** The cases still have the old text then, and the check is green. So
let CI run the script too. Add these two steps to the job of the [CI recipe](ci-recipe.md), after the step with
`evalpin check`:

<!-- steps: ci -->
```yaml
      - run: python add_context.py
      - run: git diff --exit-code -- cases/qa.jsonl
```

If the script gives a different text, the second step fails and shows the difference, and the job is red. Then the
author of the pull request runs the script and commits the cases, and `evalpin record` makes the new recordings.

- **Never run the script of a pull request from a fork on your computer.** It is code of another person, and it can read
  your API key and your logins. The contributor runs the script and commits the cases. A maintainer runs only the
  installed evalpin, as in [Pull requests from forks](ci-recipe.md#pull-requests-from-forks).
- **The script must always give the same text for the same commit.** So the documents must be in the repository, and the
  text must not contain a date or a random order. If your search needs a network or a database that changes, the step
  can fail in a pull request that changed nothing. Do not use the step then, and run the script before each `record`.
- **These steps run the code of the pull request.** `evalpin check` alone does not. So keep them after
  `evalpin check`: they then cannot change the files that it reads. The job of the CI recipe has no secret, so do not
  add one.
- The first step can need more packages. Install them in a step before it.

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
