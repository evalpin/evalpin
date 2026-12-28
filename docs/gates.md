# Choose a gate

A gate is the pass or fail decision for the score of one grader in one suite. This page helps you to choose its limits,
and it shows what to do if a gate fails. The exact rules are in the [reference](reference.md#gate). CI runs the examples
of this page and compares their output.

> Version 0.1.0 of evalpin does not have `evalpin init`, `max`, `check --write-scores`, `record --all`, the graders
> `regex` and `llm-rubric`, and the section "Gate weakened". Its output is different. The page describes the `main`
> branch.

## The three limits

| Limit | The gate fails if | Use it for |
|-------|-------------------|------------|
| `min` | The score is below this value | A quality that you always need. It needs no base branch. |
| `max_drop` | The score is lower than on the base branch by more than this value | A sudden drop in one pull request, also when the score is far above `min` |
| `max` | The score is above this value | A grader that finds something bad |

Use `min` and `max_drop` together. Ten pull requests can each make a small drop that `max_drop` permits. Only `min`
stops them.

This is an example for `max`. The grader finds an apology, and no reply must contain one. Add it at
the end of the `evalpin.yaml` that `evalpin init` writes:

<!-- lines: max -->
```yaml
      - id: no-apology
        type: regex
        options:
          pattern: '(?i)sorry'
        gate:
          max: 0
```

## The score file and the base score

`evalpin record` calculates each score from the recordings and writes it to `.evalpin/scores.json`. You commit this
file with your change. In a pull request, `evalpin check` does two things with it:

1. It calculates the scores of the pull request again. If they are different from the file, the exit code is 3. So the
   file always agrees with the recordings.
2. It reads the same file from the base branch. The score in it is the **base score**. `max_drop` limits
   the drop from this score.

After the merge, the new score is the base score of the next pull request.

`max_drop` needs a base score of the same grader. There is none in these conditions:

- The suite or the grader is new.
- The type or an option of the grader changed.
- The provider, the model, or the `params` of a [judge](reference.md#llm-rubric) changed.

Then `check` prints a notice or a warning, and only `min` and `max` apply. So set `min` too.

In a pull request on GitHub, `check` finds the base branch. On your computer, name it with `--base-ref`, for example
`evalpin check --base-ref main`. Without a base branch, `max_drop` does not apply.

The score file also contains the limits. If you change only a limit, you need no new recording and no API key. The
example is the project that `evalpin init` writes. Change the gate in `evalpin.yaml`:

<!-- lines: gate -->
```yaml
        gate:
          min: 0.4
          max_drop: 0.1
```

Then write the score file again, and commit it:

<!-- commands: gate -->
```bash
evalpin check                  # exit 3
evalpin check --write-scores   # exit 0
evalpin check                  # exit 0
```

## The 1/n rule

`exact`, `contains`, and `regex` give 0 or 1 for each case. In a suite with n cases, one changed case moves the score
by 1/n. So a `max_drop` below 1/n fails when only one case becomes wrong. If the gate fails with such a
`max_drop`, `check` says it, but not for a `max_drop` of 0.

With a `scale` above 2 and no `pass_at`, a judge has more than two possible scores, so its steps are smaller. The
reference has [the size of a step](reference.md#gate-of-a-judge). With `pass_at`, a judge gives 0 or 1 for each case, so
one changed case moves the score by 1/n here too.

To permit k wrong cases more than the base branch, set `max_drop` to k/n. Round it up to 4 decimal
places. A drop that is equal to `max_drop` passes.

The project of `evalpin init` has 4 cases, so one case is 0.25 of the score. Commit the gate from above on `main`. Then
make a branch, and change `reply: "7"` to `reply: seven` in `evalpin.yaml`. One more wrong reply fails the gate:

<!-- commands: drop -->
```bash
evalpin record                  # exit 0
evalpin check --base-ref main   # exit 1
```

<!-- output: drop -->
```text
                        score   base    needs   min     max_drop
FAIL   qa/exact-answer  0.5000  0.7500  0.6500  0.4000  0.1000
       over max_drop: dropped 0.2500 from main, the limit is 0.1000
       one case changes this score by up to 0.2500, which is more than max_drop 0.1000
       2 of 4 replies are wrong:
         q-2  expected "7"  got "seven"  now wrong
         q-4  expected "Mercury"  got "Venus"
```

## Example with 20 cases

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

## Number of cases and noise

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

## If a gate fails

1. Run `evalpin check --base-ref main`, and read the wrong replies. `now wrong` marks a reply that was right on the base
   branch, if its `expected` text is the same. Do not change a limit first.
2. If the prompt or the model is worse, correct it, and run `evalpin record` again.
3. If the reply is good and the `expected` text is wrong, correct the case. A reviewer must read this change.
   Then run `evalpin check --write-scores`. If the suite has a judge, run `evalpin record`.
4. If you accept the lower score, change the limit, and run `evalpin check --write-scores`. In the pull request, `check`
   shows the change to the reviewer:

<!-- output: weaker -->
```text
Gate weakened from main: 1 change
       qa/exact-answer: max_drop is higher: was 0.1000, now 0.2500
       A reviewer must accept this. It has no effect on the exit code.
```

The [trust model](how-it-works.md#trust-model) shows what else a reviewer must read.
