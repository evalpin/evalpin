# Make your first suite

This page starts with an empty folder and ends with a check that protects your own prompt. You need an API key of a
provider with an OpenAI-compatible API. For an example with no key, use the [quickstart](../README.md#quickstart).

Install evalpin with [`uv`](https://docs.astral.sh/uv/): `uv tool install evalpin`. The
[quickstart](../README.md#quickstart) has a different way, and the solution if your shell does not find the command.

> Version 0.1.0 of evalpin does not have `record --dry-run`, and it prints different text. With this version, go from
> step 3 to step 5. The page describes the `main` branch.

CI runs the commands of this page with a local server in the place of the provider. So the replies on this page are
scripted. The replies, the tokens, and the costs of your model are different.

## 1. Select a small task

Start with one prompt whose reply you can compare with a fixed text: a label, a number, a date, or a name. The example
sorts the messages of customers into `billing`, `bug`, and `question`. For a free text, start with a part that has a
fixed text too, and read [Write a rubric](write-a-rubric.md) later.

## 2. Write the cases

A case has the values for the prompt and the correct reply. Use real messages, and remove names and other personal data
first: the cases, the prompts, and the replies go into your repository. Write `expected` before you see a reply of the
model.

Make an empty folder in your repository, and write the file `cases.jsonl` in it. Each line is one case:

<!-- file: cases.jsonl -->
```json
{"id": "paid-twice", "vars": {"message": "You charged my card two times."}, "expected": "billing"}
{"id": "crash", "vars": {"message": "The app closes when I open a photo."}, "expected": "bug"}
{"id": "export", "vars": {"message": "Can I export my data?"}, "expected": "question"}
{"id": "refund", "vars": {"message": "When do I get my money back?"}, "expected": "billing"}
{"id": "login", "vars": {"message": "Since the update I cannot log in."}, "expected": "bug"}
```

Five cases are enough to start. Use 20 or more before you trust the gate, and include messages that are difficult.

## 3. Write the prompt and the config

This is `prompt.yaml`. `{{ message }}` is the value from `vars` of the case:

<!-- file: prompt.yaml -->
```yaml
messages:
  - role: system
    content: "Give the message of a customer one label: billing, bug, or question."
  - role: user
    content: "{{ message }}"
```

This is `evalpin.yaml`. Replace `your-model` in the two places with the name of your model, and write its real prices:

<!-- file: evalpin.yaml -->
```yaml
version: 1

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
  max_cost_usd: 0.05

suites:
  - name: labels
    provider: openai
    model: your-model
    params:
      max_completion_tokens: 2000
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: label
        type: exact
```

- For a different provider, change `base_url`, and put its host in the environment variable
  [`EVALPIN_ALLOWED_HOSTS`](reference.md#providers).
- The output limit has two names. The example uses `max_completion_tokens`, because some models of OpenAI
  [refuse `max_tokens`](reference.md#params). A different provider can know only `max_tokens`. Look in the docs of
  your provider before the first call: a provider can ignore a name that it does not know, and then the spend cap does
  not hold.
- The limit includes the tokens that a model uses to think. If it is too low, the reply can be empty, and you pay
  for the call. `check` then shows a notice with `finish_reason`. For such a model, OpenAI
  [recommends](https://developers.openai.com/api/docs/guides/reasoning#allocating-space-for-reasoning) 25,000 tokens or
  more at the start. A higher limit also gives a higher worst-case cost, so you can need a higher `max_cost_usd`.

## 4. Look at the cost before you pay

<!-- commands: plan -->
```bash
evalpin record --dry-run     # exit 0
```

<!-- output: plan -->
```text
evalpin record  5 calls
highest possible cost $0.0050727 with no retry, spend cap $0.05
provider openai: host api.openai.com, key from providers.openai.api_key_env

result: exit 0 OK (dry run, 5 calls, at most $0.0050727 with no retry)
```

This makes no call, and it needs no API key. The cost is the calculated highest cost with no retry. If it is above
`max_cost_usd`, `record` makes no call and exits with 4.

## 5. Record the replies

Put your API key in the environment variable `OPENAI_API_KEY`. Then record:

<!-- commands: record -->
```bash
evalpin record               # exit 0
evalpin check                # exit 0
```

<!-- output: record -->
```text
DONE   labels/paid-twice  24 in, 2 out  $0.0000034
DONE   labels/crash       25 in, 2 out  $0.0000035
DONE   labels/export      22 in, 2 out  $0.0000032
DONE   labels/refund      24 in, 2 out  $0.0000034
DONE   labels/login       25 in, 2 out  $0.0000035
total  5 of 5 recordings  120 in, 10 out  $0.000017

score  labels/label  0.6000
```

`record` made one call for each case, and it wrote the replies to `.evalpin/`. `check` calls no model and needs no key.

## 6. Read each reply that is wrong

The suite has no gate yet, so `check` shows no wrong reply. Add one below the grader in `evalpin.yaml`:

<!-- lines: gate -->
```yaml
        gate:
          min: 0.8
```

The score file also holds the gate, so run `record` again. It makes no call:

<!-- commands: gate -->
```bash
evalpin record               # exit 0
evalpin check                # exit 1
```

<!-- output: gate -->
```text
FAIL   labels/label  0.6000  0.8000  0.8000  -
       below min: 0.6000 < 0.8000
       2 of 5 replies are wrong:
         crash  expected "bug"  got "Bug."
         login  expected "bug"  got "question"
```

Do not lower the gate now. Find the cause of each wrong reply first:

| Cause | What to do |
|-------|------------|
| The reply is right, but its form is not | Say the form in the prompt, or set an [option](reference.md#graders). |
| The prompt does not say what you want | Correct the prompt. |
| Your `expected` text is wrong | Correct the case. |
| The model cannot do it | Use a different model, or keep the case and set the gate below the score. |

Here, `Bug.` has the wrong form, and the prompt does not say that a problem with the login is a bug. So the two
causes are in the prompt.

## 7. Correct the prompt

Change the system message in `prompt.yaml`:

<!-- lines: prompt -->
```yaml
    content: >-
      Give the message of a customer one label: billing, bug, or question.
      If something does not work, the label is bug.
      Write only the label, in lower case, with no period.
```

The recordings are now stale, because the request changed. `check` finds this, and `record` calls the model again. This
costs money again:

<!-- commands: prompt -->
```bash
evalpin check                # exit 3
evalpin record               # exit 0
evalpin check                # exit 0
```

<!-- output: prompt -->
```text
                     score   needs   min     max_drop
PASS   labels/label  1.0000  0.8000  0.8000  -
```

A score of 1.0000 with five cases does not prove that the prompt is good. It shows only that these five replies are
right.

## 8. Commit the suite

Commit `evalpin.yaml`, `prompt.yaml`, `cases.jsonl`, and the folder `.evalpin/`. The recordings are a part of your
project: a reviewer sees each changed reply as a diff.

Then do these steps:

1. Copy the workflow from the [CI recipe](ci-recipe.md). It runs `evalpin check` for each pull request.
   If your files are in a folder of the repository, add `--config <folder>/evalpin.yaml` to the command.
   [Check your first pull request](first-pull-request.md) shows each step with an example.
2. Add cases. Each wrong reply that a user finds is a good new case.
3. With 20 cases or more, add `max_drop` to the gate. See [Choose a gate](gates.md).
