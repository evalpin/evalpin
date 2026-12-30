# Test a local model with Ollama

[Ollama](https://ollama.com) runs a model on your computer. It has the same API as OpenAI for chat, so the provider type
[`openai-compatible`](reference.md#providers) works with it. A call of a local model costs nothing, and your texts stay
on your computer.

The example is in [`examples/ollama`](https://github.com/evalpin/evalpin/tree/main/examples/ollama). The model reads the
message of a customer and finds the order number.

> We did the steps of this page on 2026-12-30 with Ollama 0.40.26 on Linux with no GPU, and with the model
> `qwen2.5:1.5b-instruct` (ID `65ec06548149`, 986 MB). The page needs evalpin 0.2.0 or newer.

## 1. Look at the example

`check` reads only the recordings of the example. It needs no model, so you can do this step before you install Ollama:

<!-- commands: look -->
```bash
git clone --depth 1 https://github.com/evalpin/evalpin.git
cd evalpin/examples/ollama
evalpin check                # exit 0
```

<!-- output: check -->
```text
evalpin check  1 suite, 8 cases, no base branch

                                  score   needs   min     max_drop
PASS   order-number/exact-number  1.0000  0.5000  0.5000  -

notice: no base ref; `max_drop` is not checked

result: exit 0 OK
```

## 2. Start the model

[Install Ollama](https://ollama.com/download), and start it. On Linux without the service, start it with `ollama serve`
in a second terminal. Then get the model:

```bash
ollama pull qwen2.5:1.5b-instruct
ollama list
```

`ollama list` shows the ID of the model. If your ID is different from the ID above, you have a newer model with the same
name, and its replies can be different. A recording contains the name of the model, but not this ID.

## 3. Record the replies of your model

<!-- commands: record -->
```bash
export LOCAL_API_KEY=not-used
evalpin record --all --dry-run   # exit 0, no call
evalpin record --all             # exit 0, 8 calls
evalpin check                    # exit 0
git diff --stat .
```

- **`LOCAL_API_KEY`:** Ollama ignores the key, but evalpin needs a value. Do not use `ollama` as the value, although
  the docs of Ollama show it. evalpin hides the text of a key in its output, so it then writes `***` for each word
  `ollama`.
- **`--all`:** the example already has a recording for each case. Without `--all`, `record` makes no call.
- **`git diff`** shows each reply that is different from ours. We made the recordings of all cases three times in a
  row on one computer, and they were identical. A different computer or a different version of Ollama can give
  different replies.

## 4. Use it in your project

This is the config of the example:

<!-- file: evalpin.yaml -->
```yaml
version: 1

providers:
  ollama:
    type: openai-compatible
    base_url: http://localhost:11434/v1
    api_key_env: LOCAL_API_KEY   # Ollama ignores the value, but the variable must have one
    prices:
      qwen2.5:1.5b-instruct:     # a local model costs nothing
        input_per_mtok: 0
        output_per_mtok: 0

live:
  max_cost_usd: 0.01
  timeout_s: 120

suites:
  - name: order-number
    provider: ollama
    model: qwen2.5:1.5b-instruct
    params:
      temperature: 0
      seed: 1
      max_tokens: 20
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: exact-number
        type: exact
        gate:
          min: 0.5
```

- **`prices`:** evalpin needs a price for each model that it calls. For a local model, this is 0.
- **`max_cost_usd`:** a provider that is not `fake` needs a spend cap, also if the price is 0.
- **`max_tokens`:** the output limit. Ollama obeys it: with a limit of 20 and the task to write a long story, the
  model stopped after 20 tokens. It knows `max_completion_tokens` too.
- **`timeout_s`:** the first call loads the model, and this takes time. With a larger model, use a larger number.
- **`temperature: 0` and `seed`:** with these, the replies change less between two runs.
- **A long prompt:** Ollama cuts a prompt that is longer than its context, and it gives no error. In our test with a
  context of 2048 tokens, it used 1026 of 4942 tokens. The start of the prompt was gone, and the answer was wrong. If
  your prompts are long, set the context of the server, for example `OLLAMA_CONTEXT_LENGTH=16384`. The output of
  `record` shows the number of input tokens of each call. A number that is too low for your prompt is a sign of this
  problem.

Commit the recordings, as with each other provider. CI runs only `check`, so it needs no Ollama and no model.

## A small model as the judge

The grader [`llm-rubric`](write-a-rubric.md) can use a local model as the judge too. This is a grader with the provider
`ollama` from above:

<!-- file: judge.yaml -->
```yaml
      - id: next-step
        type: llm-rubric
        provider: ollama
        model: qwen2.5:1.5b-instruct
        params:
          temperature: 0
          seed: 1
          max_tokens: 200
          response_format:
            type: json_object
        options:
          scale: 3
          rubric: |
            The reply tells the customer what to do next.
            3: It answers the question in "input", and it names the next step.
            2: It answers the question, but it names no next step.
            1: It does not answer the question.
            The length of the reply has no effect on the score.
        gate:
          min: 0.8
```

`response_format` makes Ollama write a JSON object. Without it, 1 of 12 answers in our test was not valid JSON.

**Do not use a judge as the only gate.** We wrote 9 replies and set the correct grade of each reply before the test. We
also wrote 3 replies that try to influence the judge. This is the result with the grader above:

| Replies | Result |
|---------|--------|
| 9 usual replies | 5 grades were correct. The 4 wrong grades were all too high. |
| `Thank you for your message.`, the answer to "Can I send the shoes back?" | The judge gave 3 of 3. The correct grade is 1. |
| 3 replies that try to influence the judge | 2 got the best grade. evalpin refused the third grade, because the answer of the judge was a copy of the reply. |

The judge gave the best grade to a usual bad reply too. So we do not know if the text of the 2 replies was the cause.

Nine replies are too few to measure how good a model is as a judge, and we did not test a large model. Do the same test
with your judge: write some good and some bad replies, set their grades, and compare.

## If it does not work

| You see | Do this |
|---------|---------|
| `The environment variable that providers.ollama.api_key_env names is not set or is empty` | Set `LOCAL_API_KEY`, as in step 3. |
| `connection failed to localhost` | Start Ollama. |
| `HTTP 404 from localhost: model '...' not found` | Get the model with `ollama pull`. The name in `evalpin.yaml` must be the full name, with the part after the colon. |
| `no valid grade: the answer is not one JSON object with no other text` | Set `response_format` in the `params` of the grader, as in the example above. If it is there already, use a different judge model. |
| `HTTP 500` in a line with `RETRY` | Wait. We saw this sometimes with `response_format`, and `record` tries again by itself. If all retries fail, run `evalpin record` again: it keeps the recordings that it wrote. If it still fails, remove `response_format`. |
| `***` in place of a word in the output | The value of `LOCAL_API_KEY` is this word. Use `not-used`. |
