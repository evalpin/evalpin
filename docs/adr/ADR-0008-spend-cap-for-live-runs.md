# ADR-0008: Spend cap for live runs

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

A live run costs money. A loop or a mistake must not cause a large bill. One blog post tells of a bill of
4,200 USD after a weekend with an automatic evaluation [1]. The author does not confirm the cause, so this
report has a low weight.

The prices of providers change. For example, the price of one Gemini model changes on 2027-01-01 [2]. So a
price table in evalpin can become wrong at any time.

A small run is cheap. An example: 50 calls with 500 input tokens and 300 output tokens each. With prices of
0.10 USD and 0.50 USD for 1 million tokens [3], the run costs 0.01 USD.

## Decision

1. A run that calls a real provider needs a spend cap: `--max-cost` or `live.max_cost_usd`. The `fake` provider
   costs nothing and needs no spend cap.
2. Each run also has a call cap. The default is 1,000 calls.
3. The user writes the price of each model in the config. evalpin contains no price table.
4. Before the first call, evalpin calculates the worst case of the run. If it is above the cap, evalpin makes
   no call and exits with 4.
   - Input tokens: the UTF-8 bytes of all messages, plus 16 for each message, plus 16 for the request.
   - Output tokens: `max_tokens` or `max_completion_tokens`. One of them is necessary.
5. Before each call, evalpin adds the worst case of this call to the cost until then. If the result is above the
   cap, the run stops with exit 4.
6. After a call, evalpin adds the real cost from the token counts of the provider. If there are no token counts,
   it adds the worst case.
7. After a failed call, evalpin also adds the worst case, because the provider can bill the call. There is one
   exception: the HTTP codes 400, 401, 403, 404, and 429 add 0. This is an assumption.
8. The recordings of the complete calls stay after a stop. The next run calls only for the other cases.
9. All calculations with money use decimal numbers, not floating-point numbers.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| A price table in evalpin | The user writes no prices. | Prices change [2]. A wrong table gives a wrong cap. |
| Only the limits of the provider | No code is necessary. | It does not limit one run. We recommend it as a second control. |
| A tokenizer library | A better estimate. | One more dependency, and each model has a different tokenizer. |
| No estimate before the run | Simple. | The run starts and then stops in the middle. |
| Only a call cap | Simple. | It does not limit the cost. |
| A stop after the call that goes above the cap | Simple. | The cost is then above the cap. |

## Consequences

Good:

- The cap stops a loop or a mistake before the next call.
- evalpin contains no prices that can become old.

Bad:

- The user must write the prices. A wrong price gives a wrong cap.
- The limit of one token for each byte is an assumption. A model with a different tokenizer can need more.
- A provider can bill a call that the rules count as 0. Then the real cost is higher than the number that
  evalpin shows.
- The cap does not include a param that the provider bills separately.
- The cap limits one run. It does not limit the number of runs, and it does not protect a stolen key.

## State on 2026-12-20

- The decision is in the code. The reference has [the exact rules](../reference.md#live).
- The estimate also includes the bytes of `response_format`, because a provider can bill a schema as input.
  This rule is not in the first text.
- If `max_tokens` and `max_completion_tokens` are both set, the larger number counts.
- evalpin refuses some params that can change the cost, for example `service_tier` and `web_search_options`.
- Added on 2026-12-26: `record --dry-run` ([#95](https://github.com/evalpin/evalpin/issues/95)) prints the estimate and
  makes no call.
- Added on 2026-12-26: `record` makes a call again after HTTP 429 or a 5xx error, but not after 501
  ([#94](https://github.com/evalpin/evalpin/issues/94)). Each attempt goes through the two caps, and each failed
  attempt adds its cost by the rules above. The estimate before the run does not include retries. `live.retries: 0`
  turns them off. A failed call with no retry left stops the run with exit 5.
- We tested the spend cap with simulated replies and with one real provider: the Claude API through its
  OpenAI-compatible endpoint ([#106](https://github.com/evalpin/evalpin/issues/106)). The cost in the
  recordings was equal to the tokens multiplied by the price.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | One blog post with a report of a cost of 4,200 USD. We did not verify the report. | <https://dev.to/ethanwritesai/promptfoo-is-a-ci-gate-not-an-eval-framework-treating-it-like-one-cost-us-4200-2i67> | 2026-12-13 |
| 2 | Gemini 3.6 Flash: 0.75 USD and 3.75 USD for 1 million tokens until 2026-12-31, then 1.50 USD and 7.50 USD. | <https://aistudio.google.com/docs/pricing> | 2026-12-13 |
| 3 | Claude Haiku 5.5, prompts up to 100,000 tokens: 0.10 USD and 0.50 USD for 1 million tokens. | <https://platform.claude.com/docs/en/about-claude/pricing> | 2026-12-13 |
