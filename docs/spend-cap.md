# Cost and the spend cap

`evalpin check` makes no call, so it costs nothing. `evalpin record` calls a model, and your provider can bill each
call. This page shows how to see the highest possible cost before a run, and what the spend cap can and cannot do. The
exact rules are in the [reference](reference.md#live).

> **The spend cap needs a provider that obeys the output limit.** evalpin sends the limit with each request, but it
> cannot stop a reply. If a provider ignores the limit, a run can cost more than the cap. Set a limit in the account of
> your provider too.

CI runs the example of this page with a local server in the place of the provider.

> Version 0.1.0 of evalpin does not have `evalpin init`, `record --dry-run`, and retries, and its output is different.
> The page describes the `main` branch.

## The two caps

| Cap | In `evalpin.yaml` | For one run | Default |
|-----|-------------------|-------------|---------|
| Spend cap | `max_cost_usd` in `live` | `--max-cost USD` | None. A provider that is not `fake` needs one. |
| Call cap | `max_calls` in `live` | `--max-calls N` | 1000 |

Each cap applies to one run. A second run starts again at zero.

## Look at the cost first

The example is the project that `evalpin init` writes, with a provider that costs money. The prices are only an
example. Write this text to `evalpin.yaml`:

<!-- file: evalpin.yaml -->
```yaml
version: 1

providers:
  openai:
    type: openai-compatible
    base_url: https://api.openai.com/v1
    api_key_env: OPENAI_API_KEY
    prices:
      your-model:
        input_per_mtok: 2.00     # USD for 1 million tokens
        output_per_mtok: 10.00

live:
  max_cost_usd: 0.10

suites:
  - name: qa
    provider: openai
    model: your-model
    params:
      max_completion_tokens: 2000
    prompt: prompts/qa.yaml
    cases: cases/qa.jsonl
    graders:
      - id: exact-answer
        type: exact
        gate:
          min: 0.7
```

A dry run makes no call, writes no file, and needs no API key:

<!-- commands: plan -->
```bash
evalpin record --dry-run                   # exit 0
evalpin record --dry-run --max-cost 0.05   # exit 4
```

The second command has a cap that is too low, so it stops with exit 4. The output of the first command:

<!-- output: plan -->
```text
evalpin record  4 calls
highest possible cost $0.08079 with no retry, spend cap $0.10
provider openai: host api.openai.com, key from providers.openai.api_key_env

result: exit 0 OK (dry run, 4 calls, at most $0.08079 with no retry)
```

## How evalpin calculates the highest cost

evalpin has no tokenizer for each model. So it uses a number that is always high enough: it counts each byte of the
messages as one token. Then it adds 16 tokens for each message, and 16 tokens for the request. For the output, it uses
the limit in `params`.

This is the calculation for the first case. Its messages are "Answer briefly." and "What is the capital of France?".

<!-- example: call -->
| Part | Tokens | Price for 1 million | Cost |
|------|--------|---------------------|------|
| Input: 15 + 30 bytes, 2 messages, 1 request | 15 + 30 + 32 + 16 = 93 | $2.00 | $0.000186 |
| Output: the limit | 2000 | $10.00 | $0.02 |
| Sum | | | $0.020186 |

The four calls together give the $0.08079 of the dry run. The output limit is the largest part of it. The real cost is
usually much lower, because most replies are shorter than the limit. `record` calculates it from the token counts that
the provider reports. If each call has 23 input tokens and 100 output tokens, the run costs $0.004184. If the provider
reports no token counts, `record` uses the worst case.

## What occurs at a cap

- **Before the first call:** if the highest possible cost is above the spend cap, `record` makes no call.
- **Before each next call:** `record` adds the worst case of this call to the cost until then. If the result is above
  the cap, it stops. The call cap also stops the run here.
- The exit code is 4 in each case. The recordings that the run wrote stay, and the score file does not change.
- Run `evalpin record` again to continue. It calls the model only for the cases that are left. The new run has a full
  cap again.

A failed call can cost money too. After HTTP 429 and most 5xx errors, `record` tries again, and all attempts together
stay in the two caps. The dry run does not include these [retries](reference.md#retries).

## What a cap cannot do

**It cannot stop a provider that ignores the output limit.** In the example, a reply has at most 2000 tokens. If the
provider sends 6000 tokens each time, `record` stops after two calls, but they cost more than the cap of $0.10:

<!-- output: ignored -->
```text
result: exit 4 BUDGET_EXCEEDED (2 of 4 recordings written, 2 calls, $0.120092)
```

A provider can also ignore the limit because it knows only the other name, `max_tokens` or `max_completion_tokens`.
Look in the docs of your provider before the first call.

There are three more limits:

- **It cannot know the real prices.** It uses the prices in `evalpin.yaml`. If they are too low, the cap is too high.
  A pull request can change them, so read its diff before you run `record` for it.
- **It cannot see each cost.** A provider can bill some parameters separately. evalpin includes only the messages,
  `response_format`, and the output.
- **It does not add up your runs.** Ten runs can cost ten times the cap.

So the cap protects you from a mistake, for example a cases file that is much larger than you think. Only the limit in the account of your
provider is a limit for all runs.

## Cost of a judge

With the grader [`llm-rubric`](reference.md#llm-rubric), `record` also calls a second model for each reply. The judge
needs its own price and its own output limit. Its calls count for the same two caps, and the dry run includes them.

## Choose a cap

1. Run `evalpin record --all --dry-run`. It shows the highest possible cost of all cases.
2. Set `max_cost_usd` a little above this number.
3. If the number is much too high, lower the output limit, but not below what the model needs. The limit includes the
   tokens that a model uses to think. A reply that the limit cuts can get a score of 0.
4. For one large run, use `--max-cost` and do not change the file.
