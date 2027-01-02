# ADR-0014: A terminal app as an extra, with Textual

- Status: Withdrawn on 2027-01-02, before a release had the app
- Date: 2026-12-28

## Context

`evalpin check` prints its result one time. For a project with many cases, a person then asks more questions: which
replies are wrong, what was the reply on the base branch, and which change made 36 recordings stale? Today the
person reads files or starts other commands.

A full-screen app in the terminal can answer these questions in one place. It needs code for keys, a list, a layout,
and tests of all this. evalpin has six direct runtime dependencies, and
[ADR-0003](ADR-0003-minimal-dependencies.md) asks for a decision record before a new one. Rich, which evalpin
uses, prints text and has no list that a person can move in.

Most installations of evalpin run in CI. They must not get more packages for an app that no job can use.

## Decision

1. Add one command, `evalpin ui`. It shows the result of `check` for the files on disk, in a full-screen app.
2. Write it with Textual. Textual is not a runtime dependency of evalpin. It is in an extra with the name `ui`:
   `pip install "evalpin[ui]"` or `uv tool install "evalpin[ui]"`. The six dependencies of a normal installation do
   not change.
3. Permit only one major version of Textual at a time. The first range is `>=8.2.8,<9`.
4. Only one module imports Textual, and only the command `ui` loads this module. A test makes sure that `check`,
   `record`, and `init` work in an installation without Textual, and that they do not load it if it is there.
5. Without the extra, `evalpin ui` prints the commands that install it, and stops with exit 2. It does the same kind of
   stop if there is no terminal or if the variable `CI` is set.
6. The app has no rules of its own. The scores, the limits, and the words come from the same functions as the output
   of `check`. So the app and `check` never disagree. The gate of a pull request stays `evalpin check`.
7. The app changes no file of the project until the user answers a question with `y`. After a "no", an empty folder for
   recordings can stay, because `record` tests its folders before it has the plan.
8. A run in the app is the same code as the command `record`, with the same rules
   ([ADR-0008](ADR-0008-spend-cap-for-live-runs.md)). Before the first call, the app asks. The question has the number
   of calls, each host, and the cost in the words of `record`: the highest possible cost with no retry, and the spend
   cap. If a judge must grade new replies, it is an estimated cost. A retry can add to this cost, so the spend cap is
   the limit of the run. Each run has its own spend cap.
9. Only `y` starts a run, and only after the question was visible for one second with no key. Any other key closes the
   question. If there is nothing to call, the app also asks before it writes the scores.
10. A user can stop a run after the current call. The recordings of the complete calls stay, as in `record`. To
    continue is a new run with a new question.
11. If the app ends for any reason, no new call starts. A question with no answer is a "no".
12. Each text of a project or a provider goes through the same function as in the output of `check` before the app shows
    it. The function makes control characters visible, and it hides the API keys of the config. Textual does not do this
    [1]. The app registers these keys when it starts. It cannot know a key that is not in the environment. With a short
    key, such as `x` for a local server, the app also hides the same letters in a reply. `check` loads no key, so it
    shows them. The app never gives such a text to Textual as markup, because markup can contain a link that starts an
    action.
13. The app turns off the parts of Textual that it does not need: the variables that press keys, write a log, or load a
    different driver [2], and the command palette, which can write a picture of the screen to a file.
14. If the app has a bug, evalpin prints its own short message and stops with exit 70. Textual prints the values of
    local variables, and one of them can be an API key [12]. So evalpin replaces this part of Textual.
    With `--verbose`, evalpin adds its own traceback, with no API key and no values of local variables.
15. The app uses the 16 colors of the terminal theme and no background colors, as `check` does in a terminal. Each
    color also has a word or a symbol. `NO_COLOR` removes the colors.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| Textual as an extra | Lists, scroll areas, keys, and a mode for tests with no terminal [3]. It uses Rich, which evalpin has. MIT license [4]. Linux, macOS, and Windows [5]. | A second kind of installation. Four more packages for its users [6]. |
| Textual as a normal dependency | One kind of installation. | Each CI job gets the four packages and never uses them. |
| Only Rich | No new package. | Rich cannot read single keys. evalpin then needs its own code for keys on each system. |
| `curses` of the standard library | No new package on Linux and macOS. | Python for Windows does not include it [7]. evalpin needs its own list, layout, and tests. |
| prompt_toolkit | One small dependency [8]. | It is made for prompts. A screen with a list and details needs more of our own code (our opinion). |
| urwid | A full set of widgets. | LGPL license [9]. All direct dependencies of evalpin have a permissive license today. |
| A separate package `evalpin-ui` | The core repository has no code of the app. | Two releases that must fit together. The app needs the internal data of `check`, which is not a public API. |
| A page in a browser | More room and pictures. | A local web server, or a file with all replies. The Markdown report already serves a pull request. |
| No app | Nothing to maintain. | The questions of the context stay open. |

## Consequences

Good:

- A normal installation gets no new package, and a CI job does not change.
- A person sees the wrong replies, the replies of the base branch, and the changed prompts in one place.
- Tests can press keys and read the screen with no terminal [3].

Bad:

- Textual had eight new major versions between December 2024 and February 2026 [4]. Each one can break the app. The
  range of versions stops this for users, and an update is work for us.
- In May 2025, the company behind Textual said that it closes, and that Textual continues as an open source
  project [10]. The last release is from 2026-06-30, and the repository had a change on 2026-12-14 [4, 11]. If
  Textual gets no more fixes, we can remove the extra, and all other commands stay as they are.
- `pip` selects the versions of the extra on the computer of the user. Our lock file protects only our tests.
- The process of `evalpin ui` can call a provider after the answer `y`. The rule "only `record` calls a provider" of
  [ADR-0004](ADR-0004-check-record-split.md) then means the code of `record`, not only the command. The rule for
  `check` does not change: its code cannot reach a provider.
- Points 13 and 14 use parts of Textual that are not in its public API or can change. A test for each of them must
  fail if an update of Textual changes the behavior.
- A full-screen app is difficult for a screen reader. The plain output of `check` stays for this reason.

## State on 2026-12-28

There is no code of the app yet, and no released version has the extra `ui`. These points are open:

- We tested a prototype on Linux only. Nobody tested this design in Windows Terminal, in macOS Terminal, or with the
  mouse.
- When the first part of the app is in evalpin, [ADR-0003](ADR-0003-minimal-dependencies.md) and
  [ADR-0004](ADR-0004-check-record-split.md) each get a sentence about it.

Added on 2026-12-30: the code has the first part of the app. It shows the result of `check` and has the key `q`. It
starts no run and asks no question. The rules of points 7 to 11 are in a module with tests, but no screen uses it yet.

Added later on 2026-12-30: the app has the list, the details, the search, and the key `r` for a run of `record`. The
screen uses the module with the rules of points 7 to 11.

ADR-0003 and ADR-0004 have their sentences. No released version has the extra `ui` yet.

## Withdrawn on 2027-01-02

We removed the app, the extra `ui`, and their tests before a release had them. The result of `check` and the Markdown
report are sufficient for now, and the app was a large part of the code. The text above stays, because it has the
reasons and the tests for a new try.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | A text with the start of an escape sequence (`ESC ] 0 ;`) came to the terminal with no change. | Our test with Textual 8.2.8 in a pseudo-terminal on Linux | 2026-12-28 |
| 2 | With `TEXTUAL_PRESS=r,y`, an app got the two keys with no input from a person. `TEXTUAL_LOG` wrote a file. | Our test with Textual 8.2.8 | 2026-12-28 |
| 3 | `run_test()` runs an app in "headless mode" and can press keys. | <https://textual.textualize.io/guide/testing/> | 2026-12-28 |
| 4 | Textual 8.2.8: MIT license, status Production/Stable, release on 2026-06-30. 1.0.0 is from 2024-12-12, and 8.0.0 is from 2026-02-16. | <https://pypi.org/pypi/textual/json> | 2026-12-28 |
| 5 | "Textual runs on Linux, macOS, Windows and probably any OS where Python also runs." | <https://textual.textualize.io/getting_started/> | 2026-12-28 |
| 6 | The extra adds textual, mdit-py-plugins, linkify-it-py, and platformdirs: 26 packages in place of 22. | Our installation on Python 3.13, Linux | 2026-12-28 |
| 7 | "The Windows version of Python doesn’t include the curses module." | <https://docs.python.org/3/howto/curses.html> | 2026-12-28 |
| 8 | prompt_toolkit 3.0.53 needs only wcwidth. | <https://pypi.org/pypi/prompt_toolkit/json> | 2026-12-28 |
| 9 | urwid 5.4.0: license LGPL-2.1-only. | <https://pypi.org/pypi/urwid/json> | 2026-12-28 |
| 10 | "Textual will live on as an Open Source project." | <https://textual.textualize.io/blog/2025/05/07/the-future-of-textualize/> | 2026-12-28 |
| 11 | The last commit is from 2026-12-14. The repository is not archived. | <https://github.com/Textualize/textual> | 2026-12-28 |
| 12 | For an error in an app, Textual printed a local variable with its value, and `run()` returned with no error. | Our test with Textual 8.2.8 | 2026-12-28 |
