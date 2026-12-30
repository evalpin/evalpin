# Use the terminal app

**No release of evalpin has this app yet.** Version 0.2.0 does not know the command `evalpin ui`. The commands on this page
work with the first release that has it.

`evalpin ui` shows the result of `evalpin check` as a list in your terminal. For each reply that needs a look, you see the
question, the expected text, the reply on the base branch, and the reply now. The scores, the limits, and the words are
the same as in `check`.

Use the app on your computer, before you push. It is not a gate: when you close it, the exit code is 0, also if the
result is `FAIL`. In CI, use `evalpin check`.

## 1. Install it

The app is an extra, because it needs one more package, [Textual](https://textual.textualize.io/), and its dependencies.
A normal installation does not get them, so your CI job stays small.

- With uv: `uv tool install "evalpin[ui]@latest"`
- With pip: `pip install --upgrade "evalpin[ui]"`

Without the extra, `evalpin ui` prints how to install it and stops with exit code 2.

## 2. Take a first look

This example is the one from [Check your first pull request](first-pull-request.md). It needs no API key, because a file
of the example contains the replies. The commands are for bash. Make the example, and commit it on `main`:

<!-- commands: example -->
```bash
evalpin init demo            # exit 0
cd demo
git init -b main
git add .
git commit -m "Add an evalpin suite"
```

Now make the prompt worse. The second command changes the scripted reply to `q-2`, as a real model can do it. `sed`
keeps the old files with `.bak` after the name. You can delete them.

<!-- commands: change -->
```bash
sed -i.bak 's/Answer briefly/Answer in words/' prompts/qa.yaml
sed -i.bak 's/reply: "7"/reply: seven/' evalpin.yaml
evalpin record               # exit 0
```

Open the app, and compare with `main`:

<!-- commands: app -->
```bash
evalpin ui --base-ref main
```

In a window with 90 columns or more, you see this. In a smaller window, for example 80 x 24, the details are below the
list:

<!-- screen: start -->
```text
✕ FAIL  qa fell from 0.7500 to 0.5000. It needs 0.7000 or more.

  ✕ qa/exact-answer  0.5000  ━━━━━━━━━━────┃─────  needs 0.7000  -0.2500 from main

  notice    base ref `main` is the same commit as HEAD; only uncommitted changes are compared
  notice    recordings changed from the base: 4 modified (qa/q-1, q-2, q-3, q-4)

1 now wrong                        │ qa/q-2
› ✕ qa/q-2             seven       │ changed from main: now wrong
                                   │
1 other wrong reply                │ How many days are in a week?
  ✕ qa/q-4             Venus       │
                                   │ expected  7
                                   │ was       7
                                   │ now       seven
                                   │
                                   │ prompt    Answer in words.
                                   │

↑↓ move  space scroll  / search  a all  n next step  ? help  q quit                       1 of 2
```

The app selects the first case, `qa/q-2`. On `main`, the reply was `7`, and now it is `seven`. So the new prompt made this
reply wrong. Press `↓` to go to `qa/q-4`. This reply was wrong before too.

Press `q` to close the app. The app reads the files at the start, and again after a run that you start in the app. After
any other change of a file, close it and start it again.

## 3. Move and search

| Key | What it does |
|-----|--------------|
| `↑`, `↓`, `k`, `j` | Go to the previous or the next case. In the help and the notes, scroll. |
| `home`, `end` | Go to the first or the last case. |
| `space`, `pgdn` | Scroll down in the details. |
| `b`, `pgup` | Scroll up in the details. |
| `/` | Search in all cases. |
| `a` | Show all cases, or only what needs a look. |
| `n` | Show all scores, all notes, and the next step. |
| `r` | Record again. The app shows the cost and asks first. See [step 4](#4-record-again-from-the-app). |
| `s`, `esc` | During a run: stop it after the current call. |
| `?` | Show the keys and the marks. |
| `esc` | Go back. |
| `q`, `ctrl+q` | Close the app. |

`Ctrl-C` does not close the app. You can also select a case and scroll with the mouse.

The search looks in the names, the inputs, the expected texts, and the replies in your files. It does not look in the
replies on the base branch, which the details show as `was`. For example, press `/` and write `sun`.
The list then has only `qa/q-4`, because its question has this word. `enter` keeps this list, so that you can move in it.
`esc` ends the search.

## 4. Record again from the app

If recordings are stale or missing, you can record in the app. Change the prompt one more time, and open the app:

<!-- commands: again -->
```bash
sed -i.bak 's/in words/in one word/' prompts/qa.yaml
evalpin ui --max-cost 1
```

The app shows that the recordings are stale. Press `r`. The app makes the plan of
[`evalpin record`](reference.md#evalpin-record), and then it asks:

<!-- screen: question -->
```text
◷ STALE  4 of 4 recordings are stale. The requests changed. Record again.

Record now? This makes 4 calls.
highest possible cost $0.00 with no retry, spend cap $1.00

Press y to start. Any other key cancels.

y start  esc cancel  q quit
```

Read the cost. Then press `y` to start, or any other key to cancel. A `y` counts only after one second with no key. So a key
that you hold, or a text that you paste, does not start a run. Before your `y`, no call goes out.

The provider of this example only reads replies from a file, so the run costs nothing. With a real provider, each call can
cost money, and the question also has the host that gets your data.

- **To stop a run,** press `s` or `esc`. The current call ends, and its recording stays. To continue, press `r` again.
- **If you press `q` during a run,** no new call starts. evalpin waits for the current call, and then prints the number of
  calls and the cost.
- **After the run,** press `esc` to see the new result.

Each run has its own spend cap. So three runs with `--max-cost 1` can cost up to $3 together. If an earlier run in the app had
a cost, the question shows this money too. [Cost and the spend cap](spend-cap.md) explains the limits of a cap.

## 5. Read the screen

From top to bottom, the app shows these parts:

1. **The result.** It is the result of `check`, with the reason.
2. **The scores.** The mark `┃` on the bar is the score that is needed. With a base branch, the end of the row shows how much
   the score changed.
3. **The notes.** These are the notices and warnings of `check`. A weaker gate comes first.
4. **The list.** It has only what needs a look: changes that make recordings stale, missing recordings, wrong replies, bad
   grades, and replies that changed from the base branch. Press `a` for all cases.
5. **The details of the selected case.** They are beside the list, or below it in a window with less than 90 columns.
   `was` is the reply on the base branch, and `now` is the reply in your files.

If recordings are stale, the list has each change one time, with the number of its cases. So a new prompt for 200 cases is one
row, and the details show the old and the new text. Then press `r` to [record again](#4-record-again-from-the-app).

A green result does not say that each reply is good. The app also shows a reply that is wrong now if the score is still high
enough. [Choose a gate](gates.md) explains the limits.

## 6. If the app does not start

| Cause | What you can do |
|-------|-----------------|
| The extra is not there | Install it. See [step 1](#1-install-it). |
| The variable `CI` is set | Use `evalpin check`. The app does not run in CI. |
| The input or the output is a pipe or a file | Start the app with no pipe and no redirection. |
| `TERM` is `dumb` | Use a different terminal, or `evalpin check`. |
| `check` stops with exit code 2 | Correct the error in the message. The app needs files that `check` can read. |

These are all exit code 2. If the window is too small, the app starts and asks for 60 columns and 16 rows.

## Limits

- The app makes calls and writes recordings only after your `y`. To replace recordings that are not stale, use
  `evalpin record --all`.
- The app shows `***` in place of the API keys of your config that are in the environment. A short key, such as `x` for a
  local server, also hides this letter in the replies.
- For a screen reader, use `evalpin check`. It prints the same result as plain text.
- CI starts the app in a terminal on Linux and macOS. On Windows, CI tests it only without a terminal. We did not do a test
  in Windows Terminal yet.

The [reference](reference.md#evalpin-ui) has the flags and the exact rules.
