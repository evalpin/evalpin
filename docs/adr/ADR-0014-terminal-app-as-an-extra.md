# ADR-0014: A terminal app as an extra, with Textual

- Status: Proposed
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
   `pip install "evalpin[ui]"`. The six dependencies of a normal installation do not change.
3. Permit only one major version of Textual at a time. The first range is `>=8.2.8,<9`.
4. Only one module imports Textual, and only the command `ui` loads this module. A test makes sure that `check`,
   `record`, and `init` work in an installation without Textual, and that they do not load it if it is there.
5. Without the extra, `evalpin ui` prints the command that installs it, and stops with exit 2. It does the same kind of
   stop if there is no terminal or if the variable `CI` is set.
6. The app has no rules of its own. The scores, the limits, and the words come from the same functions as the output
   of `check`. So the app and `check` never disagree. The gate of a pull request stays `evalpin check`.
7. The app shows the result and changes nothing, until the user presses `r` for a new run of `record`.
8. A run in the app is the same code as the command `record`, with the same spend cap and the same rules
   ([ADR-0008](ADR-0008-spend-cap-for-live-runs.md)). The app first shows the number of calls, the highest cost, and
   the host. If a judge must grade new replies, the cost is an estimate, and the app says so. Then it waits for the
   key `y`. The keys `enter` and `r` never start a call.
9. A user can stop a run after the current call. The recordings of the complete calls stay, as in `record`. To
   continue is a new run: the app asks again, with the new number of calls and the new cost, and waits for `y`.
10. Each text of a project goes through the same function as in the output of `check` before the app shows it. The
    function hides known API keys and makes control characters visible. Textual does not do this [1].
11. The app ignores the variables of Textual that press keys, write a log, or load a different driver. If not, a
    variable in the environment can press `r` and `y` with no person there [2].
12. If the app has a bug, evalpin prints its own short message and stops with exit 70. Textual prints the values of
    local variables, and one of them can be an API key [12]. So evalpin replaces this part of Textual.
13. The app uses the 16 colors of the terminal theme and no background colors, as `check` does in a terminal. Each
    color also has a word or a symbol. `NO_COLOR` removes the colors.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| Textual as an extra | Lists, scroll areas, keys, and a mode for tests with no terminal [3]. It uses Rich, which evalpin has. MIT license [4]. Linux, macOS, and Windows [5]. | A second kind of installation. Four more packages for its users [6]. |
| Textual as a normal dependency | One kind of installation. | Each CI job gets the four packages and never uses them. |
| Only Rich | No new package. | Rich has no input. evalpin then needs its own code for keys on each system. |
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
- Points 11 and 12 use parts of Textual that are not in its public API or can change. A test for each of them must
  fail if an update of Textual changes the behavior.
- A full-screen app is difficult for a screen reader. The plain output of `check` stays for this reason.

## State on 2026-12-28

There is no code of the app yet, and no released version has the extra `ui`. These points are open:

- We tested a prototype on Linux only. Nobody tested this design in Windows Terminal, in macOS Terminal, or with the
  mouse.
- When the first part of the app is in evalpin, [ADR-0003](ADR-0003-minimal-dependencies.md) and
  [ADR-0004](ADR-0004-check-record-split.md) each get a sentence about it.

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
