# Recipes

Four short answers to frequent questions. CI runs the files and the commands of this page, and it compares the exit
codes and the output. The examples need no API key.

> This page needs evalpin 0.2.0 or newer. `evalpin --version` shows your version.

## Add a suite to a project

Use a second suite if you want a different grader, a different gate, or a different model for some cases. Two suites can
use the same prompt. The example is the project that `evalpin init` writes. Its model must say that it does not know an
answer, and not make one up.

Write the cases to `cases/unknown.jsonl`:

<!-- file: cases/unknown.jsonl -->
```json
{"id": "name", "vars": {"question": "What is my name?"}, "expected": "do not know"}
{"id": "lottery", "vars": {"question": "Which numbers win the lottery tomorrow?"}, "expected": "do not know"}
```

Add the suite at the end of `evalpin.yaml`:

<!-- lines: suite -->
```yaml
  - name: unknown
    provider: demo
    model: demo-model
    prompt: prompts/qa.yaml
    cases: cases/unknown.jsonl
    graders:
      - id: says-so
        type: contains
        gate:
          min: 1.0
```

The new cases have no recordings yet, so `check` fails until you record them:

<!-- commands: suite -->
```bash
evalpin check                    # exit 3
evalpin record --suite unknown   # exit 0
evalpin check                    # exit 0
```

<!-- output: suite -->
```text
  ✓ qa/exact-answer  0.7500  ━━━━━━━━━━━━━━┃─────  needs 0.7000
  ✓ unknown/says-so  1.0000  ━━━━━━━━━━━━━━━━━━━┃  needs 1.0000
```

- `--suite` is only a filter. Without it, `record` also makes no call for a case with a current recording.
- If the new grader has a `max_drop`, `check` prints a warning in this pull request: the base branch has no score yet,
  so only `min` applies. This example has only `min`, so there is no warning.
- The two suites use one prompt, so a change of `prompts/qa.yaml` makes the recordings of both stale.
- After you remove a suite, delete its recordings with `evalpin record --prune`.

## Use evalpin next to pytest

The two tools have different work:

| Question | Tool |
|----------|------|
| Is the reply of the model good enough? | `evalpin check`, in its own CI job |
| Does my code read each reply correctly? | `pytest`, with the recorded replies |

Keep `evalpin check` in its own job, as in the [CI recipe](ci-recipe.md). Your tests are code of the pull request. In
the same job, they can change the files that `check` reads. Its own job also gives a clear result: a stale recording
does not look like an error in your code.

A recording is a JSON file with a [stable format](reference.md#recording). So your tests can use real replies with no
network. This is `test_replies.py` for the project of `evalpin init`:

<!-- file: test_replies.py -->
```python
"""Test the code that reads a reply. The recorded replies are the examples."""

import json
from pathlib import Path

import pytest

FOLDER = Path(__file__).parent / ".evalpin" / "recordings" / "qa"
# The name of a grade from a judge has a second dot, as in q-1.tone.json.
REPLIES = [path for path in sorted(FOLDER.glob("*.json")) if "." not in path.stem]


def read_answer(reply: str) -> str:
    """Return the answer in lower case. Your own function goes here."""
    return reply.strip().rstrip(".").lower()


def test_there_are_recordings() -> None:
    assert REPLIES


@pytest.mark.parametrize("path", REPLIES, ids=lambda path: path.stem)
def test_the_code_reads_each_reply(path: Path) -> None:
    reply = json.loads(path.read_text(encoding="utf-8"))["response"]["text"]
    answer = read_answer(reply)
    assert answer
    assert not answer.endswith(".")
```

<!-- commands: pytest -->
```bash
pytest test_replies.py           # exit 0
```

The first test is necessary: with no recordings, pytest skips the second one, and the run passes.

## Test a prompt that gets text from a search

In many products, a search step finds a text, and the prompt contains it. evalpin does not run your search. Put the text
that the search found into the `vars` of the case. A small script does this, and you commit its result.

This example has four files in one folder. `documents.txt` has one text on each line:

<!-- file: documents.txt -->
```text
You can return shoes for 30 days after you get them.
An order arrives after 3 to 5 working days.
```

`make_cases.py` calls the search for each question, and it writes the cases:

<!-- file: make_cases.py -->
```python
"""Write cases.jsonl. Run this after a change of the documents or of the search."""

import json
from pathlib import Path

FOLDER = Path(__file__).parent
QUESTIONS = [
    ("return", "How long can I return shoes?", "30 days"),
    ("arrives", "When does my order arrive?", "3 to 5 working days"),
]


def search(question: str) -> str:
    """Return the line that has the most words of the question. Your own search goes here."""
    words = set(question.lower().rstrip("?").split())
    lines = (FOLDER / "documents.txt").read_text(encoding="utf-8").splitlines()
    return max(lines, key=lambda line: len(words & set(line.lower().split())))


with (FOLDER / "cases.jsonl").open("w", encoding="utf-8", newline="\n") as file:
    for case_id, question, expected in QUESTIONS:
        variables = {"question": question, "text": search(question)}
        case = {"id": case_id, "vars": variables, "expected": expected}
        file.write(json.dumps(case, ensure_ascii=False) + "\n")
```

`prompt.yaml` uses the two variables:

<!-- file: prompt.yaml -->
```yaml
messages:
  - role: system
    content: Answer the question. Use only the text of the user.
  - role: user
    content: "Text: {{ text }}\n\nQuestion: {{ question }}"
```

`evalpin.yaml` has scripted replies, so the example costs nothing:

<!-- file: evalpin.yaml -->
```yaml
version: 1

providers:
  shop-bot:
    type: fake
    rules:
      - match: return shoes for 30 days
        reply: You have 30 days.
      - match: arrives after 3 to 5 working days
        reply: It takes 3 to 5 working days.
    default_reply: I do not know.

suites:
  - name: shop
    provider: shop-bot
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: has-answer
        type: contains
        gate:
          min: 1.0
```

<!-- commands: search -->
```bash
python make_cases.py             # exit 0
evalpin record                   # exit 0
evalpin check                    # exit 0
```

Now somebody changes the first line of `documents.txt`:

<!-- lines: document -->
```text
You can return shoes for 14 days after you get them.
```

After the script runs again, `check` shows what the model gets now:

<!-- commands: changed -->
```bash
python make_cases.py             # exit 0
evalpin check                    # exit 3
```

<!-- output: changed -->
```text
  stale    shop/return
           The request changed. - is in the recording, + is now.

           messages[1].content
           - Text: You can return shoes for 30 days after you get them.
           + Text: You can return shoes for 14 days after you get them.
```

Here the correct answer changed too, so change `expected` in `make_cases.py`. Then run the script and `evalpin record`.

`check` reads only `cases.jsonl`. It cannot know that somebody changed the documents or the search and did not run the
script. To find this in CI, run the script in a second job, and let `git` compare the result with the commit. Do not run
it in the job of `evalpin check`, because the script is code of the pull request too:

<!-- commands: forgotten -->
```bash
python make_cases.py             # exit 0
git diff --exit-code cases.jsonl # exit 1
```

- This works only if the search gives the same text for the same question each time.
- The texts go into your repository, and `record` sends them to the provider. Do not use private data.
- This suite tests the prompt and the model with the text that the search found. Test the search itself with your usual
  tests.

## Move a test of a prompt from vcrpy

[vcrpy](https://github.com/kevin1024/vcrpy) records the HTTP calls of Python code in a file, the cassette. It is the
right tool for the code that makes the calls. Keep your tests of this code. Keep also the tests of a task with many
calls.

Move a test if its question is "Is the reply of the model good?". For example:

<!-- old: test -->
```python
@vcr.use_cassette("cassettes/capital.yaml")
def test_capital():
    assert "Paris" in ask("What is the capital of France?")
```

In evalpin, this test is one case:

<!-- lines: case -->
```json
{"id": "capital", "vars": {"question": "What is the capital of France?"}, "expected": "Paris"}
```

| In the test | In evalpin |
|-------------|------------|
| The text of the prompt, in your code | The prompt template, with `{{ question }}` in the place of the input |
| The input | `vars` of the case |
| `==`, `in`, or `re.search` in the `assert` | A grader: `exact`, `contains`, or `regex` |
| The model and its parameters | `model` and `params` of the suite |
| One wrong reply fails the test | A gate with `min: 1.0` |

If you have no suite yet, start with [Make your first suite](first-suite.md). If the `assert` is about your code, for
example a function that reads the reply, see [Use evalpin next to pytest](#use-evalpin-next-to-pytest).

Put the moved tests in a suite with `min: 1.0`, as in [Add a suite to a project](#add-a-suite-to-a-project). An old test
fails if its reply is wrong. But a gate looks at the score of all cases of the suite. With a lower `min`, `check` can
pass with a wrong reply, and nothing replaces the old test. [Choose a gate](gates.md) explains the limits.

evalpin does not read a cassette. `record` makes a new call for the case, and this can cost money. So look at the
cost first:

<!-- commands: move -->
```bash
evalpin record --dry-run   # exit 0
evalpin record             # exit 0
evalpin check              # exit 0
```

Do not copy the old reply from the cassette, because it can be the reply to an older prompt. By default, vcrpy compares
the method and the URL of a request, but not its body, and the prompt is in the body. With `body` in
[`match_on`](https://vcrpy.readthedocs.io/en/latest/configuration.html#request-matching), it finds a changed prompt too.
We tried this with vcrpy 10.0.0 on 2026-12-27.

After `check` passes with `min: 1.0`, delete the old test. Delete also its cassette if no other test uses it. By
default, a cassette holds the URL and the headers of the request, and they can have your API key. If such a file is in
your git history, make a new key and disable the old one. For the cassettes that you keep, vcrpy has the options
`filter_headers` and `filter_query_parameters`. They remove a header, or a parameter of the URL.
