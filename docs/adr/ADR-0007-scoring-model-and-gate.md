# ADR-0007: Scores and the gate

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20 and 2026-12-27, see [State on 2026-12-20](#state-on-2026-12-20) and
  [State on 2026-12-27](#state-on-2026-12-27)

## Context

A reviewer must be able to calculate the result of the gate by hand.

A model that grades other models is not always stable. One blog post tells of such a grader that gave the same
reply 0.83 and then 0.78, and its gate stopped merges [1]. A question on Hacker News names unstable
graders and slow runs as problems [2]. These are single reports with a low weight. A recording makes a grade
repeatable, but it does not make the grade correct.

In a suite with n cases, one changed case moves the score by 1/n. A tolerance below 1/n fails after one changed
case.

## Decision

1. The first version has two graders: `exact` and `contains`. They call no model.
2. A grader gives each case a score from 0 to 1. The score of the grader is the mean of these scores.
3. The calculation uses exact fractions. The result is an integer in units of 0.0001, and a half is rounded up.
   A gate value with more than 4 decimal places is an error. No comparison uses a floating-point number.
4. A gate has two rules. `min` is the lowest permitted score. `max_drop` is the largest permitted decrease from
   the base score. An equal value passes, and an increase never fails `max_drop`.
5. The score file contains a fingerprint of each grader. If the fingerprint is different from the base branch,
   `check` does not apply `max_drop` to this grader. It prints a warning and applies `min`.
6. A new suite or a new grader has no base score. `check` prints a warning and applies `min`.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| Floating-point numbers | Simple code. | A rounding difference can change the result of a gate. |
| A statistical test | It can handle noise. | It needs many cases, and a person cannot calculate it by hand. |
| A rule that no single case can become worse | Strict. | One unstable case fails the gate. |
| Only `min` | It needs no base branch. | It does not show a score that decreases but stays above `min`. |
| More than one call for each case, with the median | Less noise. | It costs more and hides how frequently the reply changes. |
| A comparison also after a change of the grader | There is always a number. | The two scores do not measure the same thing. |

## Consequences

Good:

- A person can calculate each result by hand. See
  [the example with 20 cases](../how-it-works.md#example-with-20-cases).
- The same recordings always give the same score.
- A change of a grader cannot cause a false decrease.

Bad:

- A small suite gives coarse scores. We recommend 20 cases or more.
- In a very large suite, the rounding can hide a wrong reply. With 20,000 cases, one wrong reply gives the
  score 1.0000.
- A pull request that changes a grader has a weaker gate, because `max_drop` does not apply.
- `exact` and `contains` can measure only simple replies.

## State on 2026-12-20

- The decision is in the code for `exact`, `contains`, `min`, and `max_drop`.
- These parts of the first text are planned:
  - the `regex` grader ([#93](https://github.com/evalpin/evalpin/issues/93))
  - a grader that calls a model ([#60](https://github.com/evalpin/evalpin/issues/60))
  - an upper limit `max` for a score ([#88](https://github.com/evalpin/evalpin/issues/88))
  - a list of weaker gates in the report ([#59](https://github.com/evalpin/evalpin/issues/59))
  - a warning for a `max_drop` below 1/n ([#68](https://github.com/evalpin/evalpin/issues/68))

## State on 2026-12-27

- The grader that calls a model is in the code: `llm-rubric`
  ([#60](https://github.com/evalpin/evalpin/issues/60)). A second model, the judge, gives an integer from 1 to
  `scale`, and evalpin changes it to a score from 0 to 1.
- `record` calls the judge, and `check` reads the recorded answer. So decisions 2 to 6 apply to this grader too, and
  the same recordings always give the same score.
- An answer with no valid score makes the recording stale. It is never the score 0, because it says nothing about the reply.
- The fingerprint contains the rubric, the scale, and the judge. After a change of one of them, `max_drop` does not
  apply in that pull request.
- We did not measure how frequently a judge gives a different grade to the same reply.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | One blog post with a report about a grader. We did not verify the report. | <https://dev.to/ethanwritesai/we-gated-ci-on-six-open-source-llm-eval-frameworks-only-two-survived-the-merge-queue-5elf> | 2026-12-13 |
| 2 | One question on Hacker News from 2026-08-25, with one reply. | <https://news.ycombinator.com/item?id=49430207> | 2026-12-13 |
