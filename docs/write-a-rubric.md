# Write a rubric

The grader [`llm-rubric`](reference.md#llm-rubric) asks a second model, the judge, to grade each reply. The rubric is
the text that tells the judge what a good reply is. This page shows how to write one and how to test it.

> This page needs evalpin 0.2.0 or newer. `evalpin --version` shows your version.

Use [`exact`, `contains`, or `regex`](reference.md#graders) if one of them can find a wrong reply. They cost nothing,
and they are always the same. Use a judge for a property that no fixed text shows, for example "the reply answers the question".

The example on this page needs no API key. Its two providers are `fake`, so the replies and the grades are scripted.

## 1. Decide what the judge can see

The judge sees only the last `user` message, the reply, and the `expected` text of the case. It does not see:

- the system prompt. If the reply must obey a rule from there, write the rule in the rubric.
- the messages before the last one
- your documents or your database. If the judge must know a fact, write it in `expected` of the case.

## 2. Write the text

- **Grade one property.** Use two graders for two properties. Then the output shows which one became worse.
- **Describe each score.** Use a small `scale`, and write one line for each number. If you cannot describe the
  difference between a 3 and a 4, the judge must guess it.
- **For a yes or no question, use `scale: 2`.** Then 1 is "no" with the score 0, and 2 is "yes" with the score 1. The
  score of the grader is the part of the replies that are good, and [the 1/n rule](gates.md#the-1n-rule) applies.
- **If only "good enough" is important, use `pass_at`.** With `scale: 5` and `pass_at: 4`, the grades 4 and 5 have the
  score 1, and all others have the score 0. The output still shows the grade. You can change `pass_at` with no new call.
- **Describe what a person can see in the reply.** Do not use a word such as "good" or "helpful" alone.
- **Say what has no effect,** for example the length or the style.
- **Do not ask for a format of the answer.** evalpin tells the judge to give a JSON object with a score and a reason.

| Not clear | Clear |
|-----------|-------|
| The reply is helpful. | The reply tells the customer what to do next. |
| The reply is correct and polite. | Two graders: one compares the facts with `expected`, and one grades the tone. |
| Give 1 to 5 points for the tone. | 3: friendly in each sentence. 2: neutral. 1: one sentence blames the customer. |

## 3. Make the files

Make an empty folder with these three files. This is `evalpin.yaml`:

<!-- file: evalpin.yaml -->
```yaml
version: 1

providers:
  shop-bot:
    type: fake
    rules:
      - match: send the shoes back
        reply: Yes, for 30 days. Open "My orders" and select "Return".
      - match: invoice
        reply: The invoice is in your account.
    default_reply: Thank you for your message.
  judge:
    type: fake
    rules:
      - match: Open \"My orders\"
        reply: '{"score": 3, "reason": "It answers, and it names the next step."}'
      - match: The invoice is in your account.
        reply: '{"score": 2, "reason": "It answers, but it names no next step."}'
    default_reply: '{"score": 1, "reason": "It does not answer the question."}'

suites:
  - name: support
    provider: shop-bot
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: next-step
        type: llm-rubric
        provider: judge
        model: fake-judge-1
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

This is `prompt.yaml`:

<!-- file: prompt.yaml -->
```yaml
messages:
  - role: system
    content: You help the customers of a shoe shop.
  - role: user
    content: "{{ question }}"
```

This is `cases.jsonl`:

<!-- file: cases.jsonl -->
```json
{"id": "return", "vars": {"question": "Can I send the shoes back?"}}
{"id": "invoice", "vars": {"question": "Where is my invoice?"}}
{"id": "late", "vars": {"question": "My order is late. What can I do?"}}
```

## 4. Record, and read each grade

<!-- commands: first -->
```bash
evalpin record               # exit 0
evalpin check                # exit 1
```

`record` gets the three replies, and then it asks the judge for three grades. `check` fails here on purpose, because
the gate wants 0.8. It shows the grades with the lowest ones first:

<!-- output: check -->
```text
✕ FAIL  support has the score 0.5000. It needs 0.8000 or more.

  ✕ support/next-step  0.5000  ━━━━━━━━━━──────┃───  needs 0.8000
    min 0.8000, no base branch

  2 low grades
    support/late.next-step  1/3
      reason  "It does not answer the question."
      reply   "Thank you for your message."
    support/invoice.next-step  2/3
      reason  "It answers, but it names no next step."
      reply   "The invoice is in your account."
```

The complete answer of the judge for the case `late` is in `.evalpin/recordings/support/late.next-step.json`, in
the field `response.text`.

## 5. Compare the judge with a person

A judge can be wrong, so do this before you trust its score:

1. Select 20 replies or more. Include replies that you know are bad.
2. Grade them yourself with the rubric, before you read the grades of the judge.
3. Compare the two. For each difference, find the cause: the rubric is not clear, a fact is missing in `expected`, or
   the judge is wrong.
4. Correct the rubric, and do steps 2 and 3 again.

If the judge is frequently wrong with a clear rubric, use a different model for the judge.

### Test your judge

evalpin can compare the grades in step 3 for you, but you must find the cause. Write some good replies and some bad
ones, and let the judge grade them. The two suites of this test show if the judge is wrong, and in which direction.

Make a folder `judge-test` with a copy of `prompt.yaml` and `cases.jsonl` from above, and with this `evalpin.yaml`:

<!-- file: judge-test/evalpin.yaml -->
```yaml
version: 1

providers:
  good-replies:
    type: fake
    rules:
      - match: send the shoes back
        reply: Yes. Open "My orders" and select "Return".
      - match: my invoice
        reply: It is in your account. Open "My orders" and select "Invoice".
    default_reply: I am sorry. Open "My orders" and select "Track".
  bad-replies:
    type: fake
    rules:
      - match: send the shoes back
        reply: Thank you for your message.
      - match: my invoice
        reply: The invoice is in your account.
    default_reply: We are happy to help.
  judge:
    type: fake
    rules:
      - match: The invoice is in your account.
        reply: '{"score": 2, "reason": "It names no next step."}'
      - match: Thank you for your message.
        reply: '{"score": 1, "reason": "It does not answer the question."}'
    default_reply: '{"score": 3, "reason": "It answers, and it names the next step."}'

suites:
  - name: good
    provider: good-replies
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: next-step
        type: llm-rubric
        provider: judge
        model: fake-judge-1
        options:
          scale: 3
          pass_at: 3
          rubric: |
            The reply tells the customer what to do next.
            3: It answers the question in "input", and it names the next step.
            2: It answers the question, but it names no next step.
            1: It does not answer the question.
            The length of the reply has no effect on the score.
        gate:
          min: 1
  - name: bad
    provider: bad-replies
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: next-step
        type: llm-rubric
        provider: judge
        model: fake-judge-1
        options:
          scale: 3
          pass_at: 3
          rubric: |
            The reply tells the customer what to do next.
            3: It answers the question in "input", and it names the next step.
            2: It answers the question, but it names no next step.
            1: It does not answer the question.
            The length of the reply has no effect on the score.
        gate:
          max: 0
```

The replies and the grades are scripted here, and one grade is wrong on purpose. Run the test in the folder
`judge-test`:

<!-- commands: judge -->
```bash
evalpin record               # exit 0
evalpin check                # exit 1
```

<!-- output: judge -->
```text
✕ FAIL  bad has the score 0.3333. It must be 0.0000 or less.

  ✕ bad/next-step   0.3333  ━━━━━━━─────────────  max 0.0000
    max 0.0000, no base branch
  ✓ good/next-step  1.0000  ━━━━━━━━━━━━━━━━━━━┃  needs 1.0000

  1 high grade
    bad/late.next-step  3/3 (pass_at 3)
      reason  "It answers, and it names the next step."
      reply   "We are happy to help."
```

- **The suite `bad` fails:** the judge gave a bad reply a grade of `pass_at` or more, so this grade is too high.
- **The suite `good` fails:** the judge gave a good reply a grade below `pass_at`, so this grade is too low.

For your own judge, do these steps:

1. Replace the provider `judge` with your real one, as in [step 7](#7-use-a-real-model-as-the-judge). The replies stay
   scripted, so you pay only for the grades.
2. Copy the `model`, the `params`, the rubric, and the `scale` of your grader into both suites. If you change one of
   them in your project, change it here too.
3. Set `pass_at` to the lowest grade that is correct for a good reply. The judge does not see this number.
4. Write your own cases and replies. Use replies of your model if you can, also some that are nearly good.

**Does the judge give the same grade again?** Write the grader three times in a suite, with the ids `next-step`,
`next-step-2`, and `next-step-3`. Then `record` asks the judge three times for each reply, and you pay three times.
Compare the three scores, and the grades of each reply. If the `params` have a `seed`, use a different one in each
grader.

Three equal answers are not a proof that the answer is correct. In [our test with a small local
model](ollama.md#a-small-model-as-the-judge), 4 of 9 grades were wrong, and all 4 were too high. A repeat does not find
an error that the judge makes each time. Only replies with a known grade find it.

## 6. Change the rubric

Add this line to the rubric of the example, above the line about the length:

<!-- line: rubric -->
```yaml
            A greeting is not an answer.
```

Each grade was for the old rubric. So `check` stops until you record the grades again:

<!-- commands: second -->
```bash
evalpin check                # exit 3
evalpin record               # exit 0
```

<!-- output: stale -->
```text
  stale    all 3 grades of support/next-step
           The request changed. - is in the recording, + is now.

           messages[0].content
           + A greeting is not an answer.
```

`record` keeps the replies, because only the judge changed. It makes only the three grades again.

Do not change the rubric and the prompt in the same pull request. After a change of the rubric, the old and the new
score are not comparable, and `max_drop` does not apply. Then the score of the judge does not show if the new
replies are worse.

## 7. Use a real model as the judge

Replace the provider `judge` with a real one, and write a spend cap in [`live`](reference.md#live). The page
[Reference](reference.md#providers) has the keys of a provider and the rules for the API key.

- Use a different model for the judge than for the replies if you can. A model can prefer its own text.
- Set the output limit in the `params` of the judge: `max_completion_tokens`, or
  [`max_tokens`](reference.md#params) if your provider knows only this name. The judge writes only a number and one
  sentence, but a model that thinks before it answers needs much more.
- The provider of the judge gets the last `user` message, the `expected` text, and the reply of each case.
- We tested `llm-rubric` with only one real model, a small local one (`qwen2.5:1.5b-instruct`, on 2026-12-30). We set the
  grades of 9 replies before the test. 5 grades of the model were correct, and the 4 wrong ones were too high. 2 of 3
  replies that try to influence the judge got the best grade.
  [The page about Ollama](ollama.md#a-small-model-as-the-judge) shows the test. Nine replies are too few to judge a
  model, and we did not test a strong model. Read the first grades of your judge with care.

Then select [the values of the gate](reference.md#gate-of-a-judge). Do not use a judge as the only gate: a text in a
case or in a reply [can convince it](reference.md#llm-rubric) to give a high grade.
