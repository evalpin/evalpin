# Check your first pull request

This page adds evalpin to a repository on GitHub with the [GitHub Action](ci-recipe.md#the-github-action). At the end, a
pull request that makes a prompt worse has a red check. You need no API key, because a file of the example contains the
replies.

You need evalpin 0.2.0 or newer, [`git`](https://git-scm.com), and a repository on GitHub with the branch `main`.
Install evalpin with [`uv`](https://docs.astral.sh/uv/): `uv tool install evalpin@latest`.

CI runs the commands of this page and the scripts of the Action, with a local repository in the place of GitHub. We did
not do the steps in the web pages of GitHub in a test.

## 1. Put a suite on the main branch

If you have a suite, commit it on `main`, do steps 2 and 3 with it, and read the other steps. If not, make the example
in the top folder of your repository:

<!-- commands: suite -->
```bash
evalpin init                 # exit 0
evalpin check                # exit 0
git add evalpin.yaml prompts cases .evalpin
git commit -m "Add an evalpin suite"
git push -u origin main
```

The score of the example is 0.7500, and its gate has `min: 0.7`. One of the four replies is wrong on purpose.

## 2. Add the workflow in a pull request

A workflow for the event `pull_request` also runs in the pull request that adds it. So this is the first test.

Make a branch:

<!-- commands: branch -->
```bash
git switch -c add-evalpin
```

Write this text to `.github/workflows/evalpin.yml`:

<!-- file: workflow -->
```yaml
name: evalpin
on: pull_request
permissions: {}
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: evalpin/evalpin@COMMIT_SHA # v0.2.0
        with:
          config: evalpin.yaml
```

Replace `COMMIT_SHA` with the full commit SHA of the release. A person can move a tag to different code, but not a SHA.
The [GitHub CLI](https://cli.github.com) shows it:

```bash
gh api repos/evalpin/evalpin/commits/v0.2.0 --jq .sha
```

- In a private repository, remove the line `persist-credentials: false` and the `with:` above it. The Action needs these
  credentials to get the base branch.
- If `evalpin.yaml` is in a folder of the repository, write its path after `config:`.

Then commit the file, push the branch, and open a pull request to `main` on GitHub:

<!-- commands: workflow -->
```bash
git add .github/workflows/evalpin.yml
git commit -m "Check the prompts in pull requests"
git push -u origin add-evalpin
```

The job `check` starts, and it needs no secret. Its log has the scores of the pull request and of the base branch:

<!-- output: workflow -->
```text
 ✓ PASS   Every score is high enough.

                         score                         needs   base    min     max_drop
 PASS   qa/exact-answer  0.7500  ██████████████┃░░░░░  0.7000  0.7500  0.7000  -

result: exit 0 OK
```

The page **Summary** of the workflow run has the same result as a table. Merge the pull request.

## 3. Make the check required

Without a rule, a person can merge a pull request with a red check. In the settings of the repository, make a rule for
the branch `main` that requires the status check `check`. This is the name of the job in the workflow. GitHub does
not have these rules for a private repository in each plan.

## 4. Change a prompt

Get the new `main`, and make a branch:

<!-- commands: change -->
```bash
git switch main
git pull
git switch -c answer-in-words
```

In `prompts/qa.yaml`, change the text `Answer briefly.` to `Answer in words.` Then commit only this file, push the
branch, and open a pull request:

<!-- commands: push-change -->
```bash
git commit -m "Ask for words" prompts/qa.yaml
git push -u origin answer-in-words
```

The check is red, with exit code 3. The log contains:

<!-- output: stale -->
```text
 STALE  all 4 cases of qa: The request changed. - is in the recording, + is now.
        messages[0].content
         -  Answer briefly.
         +  Answer in words.

 NEXT  Run `evalpin record`, then commit the files in .evalpin/.

result: exit 3 STALE (4 stale, 0 missing)
```

The replies in the repository belong to the old prompt, so evalpin does not score them.

## 5. Record the new replies

A real model now gives different replies. In this example, you play the model: in `evalpin.yaml`, change `reply: "7"` to
`reply: seven`. Then record:

<!-- commands: record -->
```bash
evalpin record               # exit 0
evalpin check                # exit 1
```

With a real provider, `record` needs your API key and costs money. It runs on your computer, not in the pull request.

`check` finds the problem before the push. For this example, push the files too, and look at the report on GitHub:

<!-- commands: push-record -->
```bash
git add evalpin.yaml .evalpin
git commit -m "Record the replies"
git push
```

The check is red again, now with exit code 1. The log contains:

<!-- output: worse -->
```text
 ✕ FAIL   qa fell from 0.7500 to 0.5000.
  It needs 0.7000 or more.

                         score                         needs   base    min     max_drop
 FAIL   qa/exact-answer  0.5000  ██████████░░░░┃░░░░░  0.7000  0.7500  0.7000  -

2 wrong replies
 ✕  qa/q-2  expected "7"        got "seven"   now wrong
 ✕  qa/q-4  expected "Mercury"  got "Venus"
```

`now wrong` is the reply that your pull request made worse. The reply to `q-4` was wrong before.

## 6. Correct the prompt

The new prompt asks for words, but the case `q-2` expects a digit. Decide which of the two is right. Do not lower the
gate to get a green check.

Here, the digit is right. In `prompts/qa.yaml`, change the text to `Answer in words, but write numbers in digits.` Play
the model again, and change `reply: seven` back to `reply: "7"`. Then record and push:

<!-- commands: correct -->
```bash
evalpin record               # exit 0
evalpin check                # exit 0
git add evalpin.yaml prompts .evalpin
git commit -m "Ask for numbers in digits"
git push
```

The check is green, and its report lists the four changed recordings:

<!-- output: correct -->
```text
 ✓ PASS   Every score is high enough.
  Read the changed recordings before you merge.

                         score                         needs   base    min     max_drop
 PASS   qa/exact-answer  0.7500  ██████████████┃░░░░░  0.7000  0.7500  0.7000  -

 notice:  recordings changed from the base: 4 modified (qa/q-1, q-2, q-3, q-4)

result: exit 0 OK
```

## 7. Read the diff, and merge

A green check shows that the scores agree with the recordings and with the gate. It does not show that a model gave the
replies. So a reviewer reads the changed files in `.evalpin/recordings/` and the changes of `evalpin.yaml`. The list is
in [What a reviewer must read](how-it-works.md#what-a-reviewer-must-read).

Then do these steps:

1. Replace the example with your own prompt. See [Make your first suite](first-suite.md).
2. Add `max_drop` to the gate. The base branch then also gives a limit. See [Choose a gate](gates.md).
3. If other persons send pull requests from forks, read [the steps for forks](ci-recipe.md#pull-requests-from-forks).
