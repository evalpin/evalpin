# Reference

This page describes the commands, the config file, the other files of a project, the exit codes, and
the request key.

A format can still change in a 0.x release. The [changelog](../CHANGELOG.md) lists each change.

A test runs the examples on this page. It also compares the field tables with the code, and the tables of
flags with `--help`.

[How evalpin works](how-it-works.md) explains the terms and what a green check proves. The
[CI recipe](ci-recipe.md) has a job for GitHub Actions.

- [Command line](#command-line)
- [Files of a project](#files-of-a-project)
- [Config file](#config-file)
- [Prompt template](#prompt-template)
- [Cases file](#cases-file)
- [Recording](#recording)
- [Score file](#score-file)
- [Exit codes](#exit-codes)
- [Request key](#request-key)

## Command line

<!-- commands -->
| Command | What it does |
|---------|--------------|
| `evalpin check` | It compares the recordings with your files, calculates the scores, and applies the gate. It uses no network and no API key. |
| `evalpin record` | It calls the provider for each stale or missing recording. Then it writes the recordings and the score file. |
| `evalpin init` | It writes a small example project to a folder. It uses no network and no API key. |
| `evalpin ui` | It shows the result of `check` in a terminal app. It needs an extra. |

<!-- flags: evalpin -->
| Flag | Default | Meaning |
|------|---------|---------|
| `--version` | None | Print the version and stop. |
| `-v, --verbose` | Off | Print the Python traceback of an error after its message. Write the flag before the command, for example `evalpin --verbose check`. |
| `--help` | None | Print the help and stop. Each command has this flag too. |

Write the full name of a flag. A short form such as `--conf` is an error (exit 2).

The traceback goes to stderr. Each of its lines starts with a bar (`|`). evalpin replaces each API key that it
loaded with `***`. For an error in a file, the traceback shows the name of the field and not its value. But it
can have file paths and text of your cases, so read it before you publish it.

### evalpin check

<!-- flags: check -->
| Flag | Default | Meaning |
|------|---------|---------|
| `--config PATH` | `evalpin.yaml` | The config file. All other files of the project are relative to its folder. |
| `--suite NAME` | All suites | Check only this suite. Repeat the flag for more suites. An unknown name is exit 2. |
| `--base-ref REF` | `origin/$GITHUB_BASE_REF`, if this variable is set | The branch, tag, or commit to compare with. See [Gate](#gate). |
| `--report-md PATH` | No file | Write the [report](#report) to this file. The path is relative to the current folder. |
| `--report-json PATH` | No file | Write the [JSON report](#json-report) to this file. The path is relative to the current folder. |
| `--write-scores` | Off | Write the [score file](#score-file) from the recordings. Do not use it in a CI job. |
| `--help` | None | Print the help and stop. |

The plain text has these parts, in this order. The terminal and the log of GitHub Actions do not have parts 1 and 6:

1. The number of suites and cases, and the base branch.
2. What makes the gate weaker than on the base branch. See [Gate weakened](#gate-weakened).
3. The stale recordings with their changes, the missing recordings, and each difference between the score
   file and the recordings. If a gate failed, part 4 comes before this part.
4. A table with a row for each metric. The metrics that fail are the first rows. Each of them has a line for
   each rule that fails, and the first 5 wrong replies. For a [judge](#llm-rubric), these are the 5 worst grades.
   If a score is above `max`, and the gate also has `min` or `max_drop`, there is no list, because no single reply
   is wrong.
   If `max_drop` fails and is smaller than the change of one case, or of one point of a judge, one more line says
   so. "The 1/n rule" in [Choose a gate](gates.md) shows how to correct it. A `max_drop` of 0 has no such line.
5. The replies and the grades that changed from the base branch. See [Changed replies](#changed-replies) and
   [Changed grades](#changed-grades).
6. The suites with no scores, because one of their recordings is stale or missing.
7. The [notices and warnings](#notices-and-warnings), and the changed recordings.
8. The next step after `next:`, if the check fails or if `--write-scores` writes a new score file.
9. The result, for example `result: exit 0 OK`. The codes are in [Exit codes](#exit-codes).

A script can use the exit code, the line that starts with `result:`, and the
[JSON report](#json-report). The other lines are for people, and
they can change in each version. `check` writes the reports and the score file after the line `result:`. If it
cannot write one of them, the exit code is 2, also if the line has a different code. So if the two disagree,
use the exit code.

The place of the output sets its form. Each form has the same result and the same last line:

| Place | Form |
|-------|------|
| A terminal with 24-bit color and 72 columns or more | A short form: the result in the first line, one row for each score, and the colors of your terminal theme. |
| The log of GitHub Actions | Text with colored labels. A pipe in a job also gets this form. |
| All other places, for example a file, a pipe, or a small terminal | Plain text with no color codes. |

The line `result:` never has color codes. To get the plain text in each place, set the environment variable
`NO_COLOR` to `1`. evalpin finds 24-bit color with the variables `COLORTERM` and `WT_SESSION`.

The short form shows the first 5 wrong replies. The log of GitHub Actions shows the first 20. In the short
form, a score that passes shows only the score that it needs, or `max` if this is the only limit. A second row
shows each limit if the score fails, if evalpin cannot fully check it, or if the gate has `max` and a different limit.

The columns of the table are:

| Column | Meaning |
|--------|---------|
| `score` | The score of this run. |
| `base` | The score of the base branch. The column is there only with a base branch. |
| `needs` | The lowest score that passes: the higher of `min` and (`base` - `max_drop`). |
| `min`, `max_drop`, `max` | The limits in the config. If `check` cannot use `max_drop`, a line below the row says why. The column `max` is there only if a gate has this limit. |

Recordings that are stale for the same reason and with the same change are one block. The text of a case
can be a part of the change, and then the change is different in each case. More than 3 such blocks of one
suite with the same changed fields become one block with one example.

A wrong reply is a reply with the score 0. If `max` is the only limit in the gate, it is a reply with a score
above 0. For a [`regex`](#graders) grader, the line says `does not match the pattern` or `matches the pattern`, and
not the `expected` text. If a list shows a reply one time for all graders, and the reply has both problems, each
text names its graders: `does not match the pattern (short), matches the pattern (no-apology)`. The output shows a
maximum of 60 characters of each text, and of 120 for the reason of a judge.

Errors and the annotation for GitHub Actions go to stderr. All other lines go to stdout.

GitHub Actions reads a text such as `##[name]` or `::name::` in a job log as a command. A pull request can
put such a text in a file. So `check` and `record` print it with a backslash: `##\[name]` and `:\:name::`.
The report does the same.

If `check` finishes with exit 1 or 3 in GitHub Actions, it writes one such command itself, as the last line:

<!-- example: annotation -->
```text
::error title=evalpin check::The gate fails: math/exact-answer 0.5000 (min 0.7000). The log and the job summary have the details.
```

- GitHub shows it as an error annotation on the page of the run.
- It has only fixed words, numbers, and the names of suites and graders. It has no reply and no reason of a
  judge. It names a maximum of 5 scores.
- `check` writes it only if the variable `GITHUB_ACTIONS` is `true` and stderr is not a file. It is not in stdout and
  not in a report.
- A pull request can change the workflow and write its own annotation. So do not trust an annotation more
  than the diff.
- We did not test it with a pull request from a fork.

### Report

The report is Markdown. It has the same facts as the output: the result, the next step, what makes the gate
weaker, a row for each metric, the wrong and the changed replies, the changed grades, the stale, missing, and
changed recordings, and the notices and warnings.

- `--report-md` writes it to a file and replaces an existing file. If `check` cannot write the file, it
  exits with 2. It prints the result first.
- A pull request can add a symbolic link, so `check` does not write a report through one. A relative
  path must have no link. An absolute path must have no link after it enters a git checkout, the config
  directory, or the current folder. In a copy with no `.git`, only the config directory and the current
  folder are protected. A link in the path of `--report-md` is exit 2.
  On Windows, this protection has the same limit as the one for the [files of a project](#files-of-a-project).
- If the environment variable `GITHUB_STEP_SUMMARY` is set, `check` also appends the report to that file.
  GitHub Actions sets the variable. If `check` cannot write this file, it prints a warning.
- If the two files are the same, `check` appends the report one time.
- If the report file is the file of the standard output, for example with `--report-md /dev/stdout >> log`,
  the report comes after the output, and the text in the file stays. This is also true for `--report-json`
  and for the job summary.
- If `check` stops with an error, the report shows the error. An unknown flag, or a flag with no value, gives no
  report, and an old report stays. An unknown suite name gives a report with the error.
- A report never replaces a file of the project: the config, a prompt or cases file of a suite, or a file in
  `.evalpin/`. This is exit 2. If `check` cannot read the config, it does not know these files. Then the report
  replaces only an empty file or an earlier report. Another file does not change, and `check` prints a warning.
- The lists of the output have a limit. The report has all wrong replies, all changed replies, each different
  change of the stale recordings, and all changed recordings. A list of replies,
  grades, or missing or changed recordings shows 20 items, and the others are below `<number> more`, which you can
  open. This is also true for the differences between the score file and the recordings. The table of the metrics,
  "Gate weakened", the changes of the stale recordings, and the notices show each line.
- The report has a maximum size of 500 KiB. Above this size, a line such as
  `report truncated: 12 more changed recordings` shows how many items are missing.

### JSON report

`--report-json` writes the result for other programs. The file is one JSON object with only ASCII characters.
A score is an integer in units of 0.0001, so 8500 is the score 0.8500.

A later version of evalpin can add keys, so a reader must accept a key that it does not know. If the meaning
of a key changes, `report_version` changes.

Each report has these keys:

<!-- json: all -->
| Key | Value |
|-----|-------|
| `report_version` | The integer 1. |
| `evalpin_version` | The version of evalpin that wrote the report. |
| `exit_code` | The [exit code](#exit-codes). |
| `status` | The name of the exit code, for example `OK`, `GATE_FAILED`, `STALE`, or `USAGE_ERROR`. |

If `check` stops with an error, the report has only these keys and `errors`, a list with the error lines. If
`check` has a result, the report has these keys too:

<!-- json: result -->
| Key | Value |
|-----|-------|
| `base_ref` | The base ref, or `null` if there is none. |
| `suites` | A list with an object for each suite that was checked. |
| `gate_weakened` | A list with an object for each thing that makes the [gate weaker](#gate-weakened), or `null` if there is no base score file. |
| `suites_not_checked` | A list with the names of the suites that `--suite` leaves out. If it is not empty, `status` is only about the suites in `suites`. |
| `stale` | A list with an object for each stale recording. |
| `missing` | A list with an object for each missing recording. |
| `differences` | A list of texts: the differences between the score file and the recordings. One or more of them is exit 3. |
| `changed_recordings` | A list with an object for each recording that is different from the base branch, or `null` if there is no base ref. With `--suite`, the list has only the recordings of these suites. |
| `changed_grades` | An object with the [changed grades](#changed-grades), or `null` if there is no base ref. |
| `orphans` | A list with the paths of the [orphan recordings](#orphan-recordings), or `null` if evalpin cannot read a folder. |
| `warnings`, `notices` | Two lists with the texts of the [notices and warnings](#notices-and-warnings). |

An object of `suites` has the keys `name`, `case_count`, and `metrics`. An object of `metrics` has these keys:

<!-- json: metric -->
| Key | Value |
|-----|-------|
| `id` | The grader id. |
| `score_e4` | The score, or `null` if the suite has no score. |
| `base_score_e4` | The score of the base branch, or `null`. |
| `delta_e4` | The score minus the base score, or `null` if evalpin does not compare them. |
| `gate` | An object with `min_e4`, `max_drop_e4`, and `max_e4`, or `null` if there is no gate. A limit that is not set is `null`. |
| `result` | One word of the next table. |
| `notes` | A list with the reasons, for example `below min`, `over max_drop`, `above max`, or `no base score`. They are texts for people. A program must use `result`. |

<!-- json: words -->
| `result` | Meaning |
|----------|---------|
| `pass` | evalpin checked at least one limit, and no limit failed. |
| `fail` | The score is below `min` or above `max`, or the drop is more than `max_drop`. |
| `not_checked` | The gate has only `max_drop`, and evalpin cannot compare the score with the base: there is no base score, or the grader changed. This is not a pass. |
| `no_gate` | The config has no gate for the metric. |
| `skipped` | The suite has no score, because one of its recordings is stale or missing. |

An object of `stale` or `missing` has the keys `suite`, `case_id`, `kind`, and `grader_id`. For the reply of a
case, `kind` is `completion` and `grader_id` is `null`. For the grade of a judge, `kind` is `grading` and
`grader_id` is the id of the [`llm-rubric`](#llm-rubric) grader. An object of `stale` also has these keys:

<!-- json: stale -->
| Key | Value |
|-----|-------|
| `reason` | One word of the next table. |
| `message` | The reason as in the output. It is a text for people, and it can change. |
| `stored_key` | The request key in the recording, or `null` if evalpin cannot read the recording. |
| `current_key` | The request key of the case now. |
| `changes` | A list of objects with `path`, `old`, and `new`, one for each changed field. `old` and `new` are the text of a message, or JSON as text. `null` means that the field is not set. `path` is a text for people: if only the order of the keys changed, ` (order of keys)` is at its end. |

<!-- json: reasons -->
| `reason` | Meaning |
|----------|---------|
| `request_changed` | The request is different from the request in the recording. `changes` shows the difference. |
| `key_version_changed` | A different version of the request key made the recording. |
| `edited_by_hand` | Somebody changed the recording file. |
| `no_valid_grade` | The recorded answer of a judge has no valid score. `message` has the cause. |
| `unreadable` | evalpin cannot read the recording. `message` has the cause. |

A later version of evalpin can add a word, so a reader must accept a `reason` that it does not know.

An object of `changed_recordings` has the keys `path` and `change`. The value of `change` is `added`, `deleted`,
`modified`, or `type changed`. A path in `changed_recordings` or `orphans` starts at the folder of the config.
The Markdown report shows a changed recording with its path from the top of the repository.

An object of `gate_weakened` has these keys:

<!-- json: weaker -->
| Key | Value |
|-----|-------|
| `kind` | `min`, `max_drop`, `max`, `suite`, `grader`, or `cases`. |
| `suite`, `grader_id` | The names. `grader_id` is `null` for `suite` and `cases`. |
| `base`, `now` | For a limit: its value on the base branch and now, as an integer in units of 0.0001. `now` is `null` if the limit is removed. For `cases`: the number of cases on the base branch, and how many of these are still there. For all others: `null`. |
| `cases` | For `cases`: a list with the ids. For all others: an empty list. |

The object of `changed_grades` has the keys `count` (the number of grades that are different from the base
branch), `not_compared` (how many of them have nothing to compare), and `changes`. `changes` is a list with an
object for each grade with different points:

<!-- json: grade -->
| Key | Value |
|-----|-------|
| `suite`, `case_id`, `kind`, `grader_id` | As in `missing`. |
| `compared_with` | `same_request` or `new_reply`. |
| `base_points`, `points`, `scale` | The points on the base branch, the points now, and the best score. |
| `pass_at` | The option `pass_at` of the grader, or `null`. |
| `reason` | The first 200 characters of the reason of the judge, or `null`. |

- A text in the report can come from a file of a pull request. Do not run it, and escape it before you show it.
- The report has the full text of each prompt that changed. Do not publish the report if the prompts are secret.
- `check` replaces an existing file, and it does not write through a [symbolic link](#report) of a pull
  request. If it cannot write the file, it exits with 2.
- `check` makes an old report empty after it reads the config. If something stops the run after that, the file
  is empty or not complete, and it is not valid JSON.
- An unknown flag, or a flag with no value, gives no report. There is also no report if its path is the file of
  the Markdown report or of the job summary.

### Notices and warnings

These lines do not change the exit code. They are in the output and in the report. The last two lines of
the table are about the report, so they are only in the output, after the result.

<!-- notices -->
| Line | Cause |
|------|-------|
| ``notice: no base ref; `max_drop` is not checked`` | There is no `--base-ref` and no `GITHUB_BASE_REF`. |
| ``notice: base ref `<ref>` is the same commit as HEAD; only uncommitted changes are compared`` | For example, the run is on the base branch. |
| ``warning: no base score file at <path> on <ref>; `max_drop` and a weaker gate are not checked`` | The base branch does not use evalpin yet, or the project folder has a new name. Then nothing shows a limit that the pull request removed. |
| ``warning: <suite>/<grader>: no base score; `max_drop` is not checked`` | The suite or the grader is new, or it has a new name. |
| `warning: <suite>/<grader>: grader changed; the scores are not comparable` | The type or the options of the grader changed. If the gate has `max_drop`, the line ends with ``; `max_drop` is not checked``. |
| `warning: <suite>/<grader>: grader changed (<parts>); the scores are not comparable` | The same for a [judge](#llm-rubric), also with a new provider, `model`, or `params`. The line names the parts that are different, for example `model` or `rubric or scale`, and a new [`pass_at`](#llm-rubric) with its old value. |
| `warning: <suite>/<grader>: the grader and <number> replies changed together; no comparison shows if the replies are worse` | The pull request changed the grader and the replies. Make two pull requests, one for each change. |
| `warning: <suite>/<grader>: the grades come from <number> models: <names>` | The model names are those of the provider. The `model` of the judge can be an alias, and the provider can move it. |
| `warning: <suite>/<grader>: <number> grades come from a different model than on the base: was <name>, now <name>` | The scores are perhaps not comparable. |
| `warning: <suite>/<grader>: the number of cases changed: base <number>, now <number>` | The change added or removed cases. This alone can change the score. This line is not there if the removed cases in [Gate weakened](#gate-weakened) explain the new number completely. If the number is the same, for example with one removed and one new case, there is also no line. |
| `notice: cases file changed: <path>` | The file is different from the base branch. Look for changed `expected` values and easy new cases, and for removed cases if [Gate weakened](#gate-weakened) cannot show them: the suite has no gate, or the base branch has no score file. |
| `notice: recordings changed from the base: <list>` | The number and the names of the modified and deleted recordings, and the number of added ones. A new recording counts before `git add` too, but not if git ignores it. The report has a section for them. |
| `notice: the replies on the base are not known (<number>): <names>` | evalpin cannot read these recordings on the base branch, so it cannot compare the replies. |
| `notice: the replies on the base are not known: <reason>` | `git` cannot read the recordings of the base branch. |
| `notice: <suite>/<grader>: the replies on the base are not compared: <reason>` | The pattern of a [`regex`](#graders) grader went above a limit on these replies. So these replies are `not compared`, or `now wrong` or `worse grade` if a different grader shows it. The result does not change. |
| `notice: the grades on the base are not known: <reason>` | `git` cannot read the grades of the base branch. |
| ``notice: <suite>/<grader>: the judge is a `fake` provider, and not a model`` | The suite uses a live provider, but the grades of this [`llm-rubric`](#llm-rubric) grader are scripted. |
| `notice: removed: <name>` | The base score file has this suite or grader with no gate, and the config does not have it. With a gate, it is in the section [Gate weakened](#gate-weakened). |
| `notice: the removed cases are not known: <reason>` | `git` cannot list the recordings of the base branch, or cannot read its cases file. See [Gate weakened](#gate-weakened). |
| `notice: <number> of <number> suites checked; not checked (<number>): <names>` | You used `--suite`. |
| ``notice: replies with a `finish_reason` that is not `stop` (<number>): <names>`` | For example, the output limit cut the reply. |
| `notice: the score file keeps the old scores, because a recording is stale or missing (<number>): <names>` | You used `--write-scores`, and these suites have no new scores. Run `evalpin record`. |
| `notice: the new scores differ from .evalpin/scores.json. The last step of this run writes the file.` | You used `--write-scores`, and the scores, the graders, or the gates changed. Commit the file after the run. If the run stops with exit 2, the file does not change. |
| `notice: orphan recordings (<number>): <paths>` | No case uses these recordings. See [Orphan recordings](#orphan-recordings). |
| `notice: the orphan recordings are not known; a folder cannot be read: <reason>` | For example, you do not have the permission to read a folder in `.evalpin/`. |
| `warning: cannot write the job summary (GITHUB_STEP_SUMMARY): <reason>` | The result stays the same. |
| `warning: the report is not complete: internal error: <error>` | evalpin has a bug. The result stays the same. |
| `warning: the annotation for GitHub Actions is missing: internal error: <error>` | evalpin has a bug. The result stays the same. |

A list in a line has a maximum of 20 items. After them, the line has `and <number> more`.

### Gate weakened

`check` reads the gate from the config of the pull request. So a pull request can make the gate weaker, and
the check still passes. The section "Gate weakened" is at the top of the output and of the reports. It has a
line for each of these changes from the base branch:

- `min` is lower, or `max_drop` or `max` is higher.
- A limit, a grader, or a suite is removed. A new name is the same as a removal.
- Cases are removed. A new case does not hide a removed one.

A suite or a grader that had no gate cannot make the gate weaker. Its removal gives the notice `removed: <name>`.

The section has no effect on the exit code. **A reviewer must read it.** It is not there if nothing is weaker.

The limits and the number of cases on the base branch come from its [score file](#score-file). It has the keys
`gate` and `case_count` for this. The names of the removed cases come from the recordings and the cases file on
the base branch. The base branch can have [orphan recordings](#orphan-recordings). If a pull request then also
changes the path of the cases file, the list can have the name of an orphan, and a new case with the id of an
orphan can hide a removed case.
If the base branch has an orphan recording and also a missing recording, the section can say that a case is removed
although no case is removed. It can also miss a removed case.

With no base score file, `check` cannot compare the gates and the cases. A warning shows this. With `--suite`, `check` compares
the limits and the cases of the selected suites only.

The section does not show each way to a better score. A changed grader, also one with a lower
[`pass_at`](#llm-rubric), is in the warning `grader changed` and not in this section. A changed `expected` text or an
easy new case only has the notice `cases file changed`.

### Changed replies

A gate can pass although a good reply is wrong now, for example if a different reply is right now. So `check`
compares each reply with the reply on the base branch, and shows the texts that are different:

| Word | Meaning |
|------|---------|
| `now wrong` | A grader that is not a judge gives the new reply a worse score than the old reply. |
| `worse grade` | A [judge](#llm-rubric) gave the new reply a worse grade, and no other grader gives a worse score. |
| `not compared` | A grader cannot compare the two replies, and no other grader gives a worse score. The new reply can be worse. For example, the judge or the `expected` text changed too. |
| `same result` | The text is different, but no score changed. |
| `better grade` | A judge gave the new reply a better grade, and no other score changed. |
| `now right` | A grader that is not a judge gives the new reply a better score, and no grader gives it a worse score. |

The graders and the cases of this run score both replies. For a judge, `check` compares the two recorded grades.
A higher score is better. But if `max` is the only limit in the gate of the grader, a lower score is better, also
for a judge. With `pass_at`, a grade is only worse or better if its score changes. The gate in the config of this
run decides which score is better, also for the replies of the base branch.
The words have no effect on the exit code. The output has the replies that are `now wrong` first. It does not
show a reply again that is in the list of wrong replies of a failed metric.

### Changed grades

**A grade is a claim.** For an `exact` grader, you can see an edited reply in its text. For a
[judge](#llm-rubric), one digit in a file is sufficient, and `check` cannot find that. So `check` shows the
grades that are different from the base branch. To check them, run `evalpin record --all` in a trusted place.

`check` compares a grade with one of these grades on the base branch:

- `same request`: the grade for the same request to the judge. `check` finds it also if the grader or the case
  has a new id. Nothing in the project explains this change. It comes from `record --all`, or somebody edited
  the file. These grades are first, with the largest change that helps the score at the top.
  If more than one old file has the same request, `check` uses the file with the same name. If there is none, it
  uses the worst valid grade of the same case, and then of the full suite. So it does not hide a change that
  helps the score.
- `new reply`: the grade of the same case, for the old reply. The input can be different too, for example after a
  change of the prompt.

A grade has nothing to compare in these conditions:

- The case is new, or the suite has a new name. `check` looks only in the folder of the same suite.
- The judge, the rubric, the scale, or the `expected` text is different. A new `pass_at` does not stop the
  comparison.
- The input is different, but the reply is the same.
- The grade on the base branch is not valid, or `check` cannot read its file.

The totals are always complete, also if the list is not. The part has no effect on the exit code.

### Orphan recordings

An orphan recording is a file in `.evalpin/recordings/` that no case uses. It stays there when you remove
or rename a case, a suite, or an [`llm-rubric`](#llm-rubric) grader. It has no effect on the scores. With
`--suite`, `check` looks only in the folders of the selected suites.

`evalpin check` does not delete these files. To delete them, run [`evalpin record --prune`](#evalpin-record).

### evalpin record

<!-- flags: record -->
| Flag | Default | Meaning |
|------|---------|---------|
| `--config PATH` | `evalpin.yaml` | The config file. All other files of the project are relative to its folder. |
| `--suite NAME` | All suites | Record only this suite. Repeat the flag for more suites. An unknown name is exit 2. |
| `--max-cost USD` | `live.max_cost_usd` | The spend cap of this run, for example `1.50`. More than 0. |
| `--max-calls N` | `live.max_calls`, or 1000 | The call cap of this run. 1 or more. |
| `--all` | Off | Replace every recording of the selected suites, also the fresh ones. |
| `--dry-run` | Off | Print the number of calls and their highest possible cost, or an estimate if a [judge](#llm-rubric) grades new replies. Make no call and write no file. |
| `--prune` | Off | Delete the [orphan recordings](#orphan-recordings). |
| `--help` | None | Print the help and stop. |

- `record` does not call the provider for a fresh recording. To get new replies for the same requests, use
  `--all`. It makes a call for each case, so it can cost more than a usual run.
- With an [`llm-rubric`](#llm-rubric) grader, `record` first gets all replies. Then it makes a call for each grade
  that is stale or missing. With `--all`, it makes each grade again.
- When all replies are there, `record` calculates the highest possible cost of all grades. If the money that is left
  is not sufficient, it stops before the first grade (exit 4). Then run `evalpin record` without `--all` and with a
  higher `--max-cost`. The new replies stay, so you do not pay for them again.
- A run with `--all` replaces the recordings one after the other. A new run with `--all` starts from the first
  case. So if the call cap is below the number of cases and grades, `record --all` makes no call (exit 4).
- A pull request can add a symbolic link. So the folders in the path of `--config` must not be links after the
  path enters a git checkout. If one is, `record` makes no call and writes nothing (exit 2). A link before
  the checkout is permitted.
- This rule and the rule for the [report](#report) do not protect you if you go with `cd` into a folder that a
  pull request replaced by a link. evalpin then works in the target of the link, so look at the links of a pull
  request first.
- The two caps are in [Live](#live). A run that reaches a cap stops with exit 4. See
  [how to continue](#exit-codes).
- `--dry-run` needs no API key and no spend cap. If there is a spend cap and the highest possible cost is above
  it, the exit code is 4. A dry run does not test the key, the [permitted hosts](#providers), the call cap, or
  the permission to write. So a usual run can still stop before its first call.
- `--prune` is a usual run that also deletes files at its end. It prints the path of each deleted file. A run that
  stops deletes nothing. With `--suite`, it looks only in the folders of the selected suites. To see the files and
  delete nothing, add `--dry-run`.
- `--prune` deletes a file only if it has the name of a case or of a grade, and evalpin can read it as a recording.
  A file with the name of a grade must be the recording of a call to a judge. Before the
  delete, `record` reads the config and the cases again. If a case uses the recording then, or if the file changed
  during the run, it stays. If the config or the cases have an error then, `record` deletes nothing (exit 2).
- All other files and all folders stay. In the folder of a suite, a warning names the other files with a name in
  `.json`, and the temporary files. A link or a folder in the place of a recording has no warning. A warning names
  at most 20 files.
- `--prune` also deletes the recordings of another config in the same folder, because no case of this config uses
  them. Use [one folder for each config](#files-of-a-project).
- `record` does not apply the gate. Run `evalpin check` after it.

The output has these parts:

- The number of calls. With a spend cap or `--dry-run`, there is also the highest possible cost of all calls. Each
  provider that gets a key in a usual run has a line with its host.
- If a grade needs a reply that is not known yet, the number of calls is an upper limit, and the cost is an estimate.
  The estimate uses 4 bytes for each token of the reply. When all replies are there, a line that starts with
  `grades:` shows the real numbers. The form for a terminal with color does not have this line.
- A line for each attempt. `DONE` shows the tokens and the cost. `RETRY` shows a failed attempt, and the wait
  before the next one. `STOP` shows a call that gave no recording. `SKIP` shows the same for a grade, if the
  run continues. The cost of a failed attempt is what the provider can bill for it.
- The total, each score, and the next step. With `--prune`, there is a line for each orphan recording: `DELETE`, or
  `ORPHAN` in a dry run.
- The last line, for example `result: exit 4 BUDGET_EXCEEDED (3 of 10 recordings written, 3 calls, $0.0004)`.
  The recordings that a stopped run wrote stay. An error goes to stderr. If an error occurs before the
  first part, there is no last line. After `--dry-run` the line is, for example,
  `result: exit 0 OK (dry run, 10 calls, at most $0.0039 with no retry)`. If there is nothing to record, it is, for
  example, `result: exit 0 OK (10 recordings are fresh, 0 calls, $0.00)`.

In a terminal with color, one line shows the current call and the cost, and each suite has one row. The
table with the forms of the output is in [evalpin check](#evalpin-check), and it also applies to `record`.

### evalpin init

`evalpin init DIR` writes a small example project to the folder `DIR`. The default is the current folder. The
example has 4 cases, their recordings, and a score file. Its provider is `fake`, so `evalpin check` and
`evalpin record` work in it with no API key and no cost.

<!-- flags: init -->
| Flag | Default | Meaning |
|------|---------|---------|
| `--help` | None | Print the help and stop. |

- The output names each new file, and the next command.
- `init` never replaces a file. If one of its files is in the folder already, `init` names it and writes nothing
  (exit 2). All other files in the folder stay.
- If `init` cannot write one of the files, it deletes the files and folders that it made. So you get all files or none.
- `init` does not follow a symbolic link in the project, such as a link with the name `prompts`. If `DIR` is in a git
  checkout, the [rule of `record`](#evalpin-record) for links in the path is also the rule of `init`.

### evalpin ui

`evalpin ui` shows the result of [`evalpin check`](#evalpin-check) for the files on disk in a terminal app. Version 0.2.0
does not have this command. The app needs [Textual](https://textual.textualize.io/), which a normal installation does not
have. Install the extra `ui`. These commands also update an older evalpin:

- With pip: `pip install --upgrade "evalpin[ui]"`
- With uv: `uv tool install "evalpin[ui]@latest"`

<!-- flags: ui -->
| Flag | Default | Meaning |
|------|---------|---------|
| `--config PATH` | `evalpin.yaml` | The config file. |
| `--suite NAME` | All suites | Show only this suite. Repeat the flag for more suites. |
| `--base-ref REF` | `origin/$GITHUB_BASE_REF`, if this variable is set | The git ref of the base branch. |
| `--max-cost USD` | `live.max_cost_usd` | The spend cap for each run that you start in the app. |
| `--max-calls N` | `live.max_calls`, or 1000 | The call cap for each run that you start in the app. |
| `--help` | None | Print the help and stop. |

From top to bottom, the app shows the result, the scores, the notes, the list, and the last row with the keys. The list
has what a person must look at: changes that make a recording stale, cases with no recording, wrong replies, bad
grades, and replies that are different from the base branch. The details of the selected case are at the right side of
the list, or below it in a window with less than 90 columns.

| Key | What it does |
|-----|--------------|
| `↑`, `↓`, `k`, `j` | Go to the previous or the next item. In the help and the notes, scroll. |
| `home`, `end` | Go to the first or the last item. |
| `space`, `pgdn` | Scroll down in the details. |
| `b`, `pgup` | Scroll up in the details. |
| `/` | Search in the names, the inputs, the expected texts, and the replies of all cases. `enter` keeps the list. |
| `a` | Show all cases, or only what a person must look at. |
| `n` | Show all scores, all notes, and the next step. |
| `r` | Record what is stale or missing. The app shows the cost and asks before the first call. |
| `s`, `esc` | During a run: stop it after the current call. |
| `?` | Show the keys and the marks. |
| `esc` | Close the page, the search, or the list of all cases. |
| `q`, `ctrl+q` | Close the app. |

The mouse can select a case and scroll. The page [Use the terminal app](terminal-app.md) has an example.

- The window must have 60 columns and 16 rows or more. In a window with less than 30 rows, the app shows fewer scores
  and notes. The key `n` shows all of them.
- When you close the app, the exit code is 0, also if the result is `FAIL`. The gate of a pull request is
  `evalpin check`.
- The app reads the files at the start and after a run.
- The app does not start without the extra, if the variable `CI` is set, or if the standard input, output, or error is
  not a terminal (exit 2). A terminal with `TERM=dumb` cannot show the app, so this is exit 2 too.
- In the app, `Ctrl-C` does not stop evalpin. Press `q`.
- The app shows `***` in place of each API key of the config that is in the environment. `check` loads no key, so it
  cannot do this. A short key, such as `x` for a local server, also hides the same letters in a reply. If a key has
  a space or a line break, each part of it is hidden, so a short part can hide a normal word.

The key `r` starts a run of [`evalpin record`](#evalpin-record) for the recordings that are stale or missing:

- **The question:** the app makes the plan, and then asks. The question has the number of calls, each provider and its
  host, the highest possible cost with no retry, and the spend cap. With new replies for a judge, it is an estimated
  cost. If the call cap is lower than the number of calls, the question says that too. If
  there is nothing to call, the app asks before it writes the scores.
- **The answer:** only `y` starts the run, and only after one second with no key. Any other key cancels. If the window
  is too small for the complete question, the app does not take a `y`.
- **Before a `y`,** the app makes no call and changes no file. After a cancel, an empty folder for recordings can stay.
- **The caps:** each run has the complete spend cap and call cap again. If a run in the app had a cost before, the
  question also has the money that the app spent until now.
- **`s` or `esc`** stops the run after the current call. The new recordings stay. To continue, press `r`. This is a
  new run with a new question.
- **After a run,** the app shows the result for the new files.
- **`q` during a run:** no new call starts, and the app closes. evalpin then waits for the current call, writes its
  recording, and prints the number of calls and the cost. `Ctrl-C` ends this wait. The reply is then lost, and the
  provider can bill it.
- **If the terminal closes during a run,** no new call starts.
- **After you close the app,** the terminal shows the number of calls and the cost of the last run. If an
  earlier run also had a cost, a second line has the money of all runs.

## Files of a project

| Path | Content | Who writes it |
|------|---------|---------------|
| `evalpin.yaml` | The config | You |
| A path from the config, such as `prompts/math.yaml` | The prompt template of a suite | You |
| A path from the config, such as `cases/math.jsonl` | The cases of a suite | You |
| `.evalpin/recordings/<suite>/<case id>.json` | One recorded model reply | `evalpin record` |
| `.evalpin/recordings/<suite>/<case id>.<grader id>.json` | One recorded answer of a [judge](#llm-rubric) | `evalpin record` |
| `.evalpin/scores.json` | The scores of all suites | `evalpin record` and `evalpin check --write-scores` |

Commit all these files. The config directory is the directory of `evalpin.yaml`. The folder
`.evalpin/` is always in the config directory. Use one folder for each config, because two configs in one
folder replace the recordings and the scores of each other.

Rules for all files:

- evalpin reads each file as UTF-8. It accepts a byte order mark.
- evalpin writes UTF-8 with the line end `\n` and no byte order mark.
- evalpin writes a temporary file in the same folder and then replaces the old file. So each file is
  always complete.
- `.evalpin/` and the files in it must not be symbolic links. A link is an error (exit 2).
  On Windows, this protection is for links that are in the path before evalpin starts. A program that changes the
  path while evalpin opens the file can defeat it.

These sizes have a limit:

<!-- limits -->
| Item | Largest size | A larger one |
|------|--------------|--------------|
| The [config file](#config-file) | 1 MiB | Exit 2. |
| A [prompt template](#prompt-template) file | 1 MiB | Exit 2. |
| A [cases file](#cases-file) | 16 MiB | Exit 2. |
| The rendered messages of one case | 1 MiB | Exit 2, before the first call. |
| A recording with an empty reply: the messages and `params` of one case | 7 MiB | `record` exits with 2 before the first call. |
| The same for a call to a [judge](#llm-rubric), whose messages contain the reply | 7 MiB | `record` exits with 2 before the first call to a judge. |
| A [recording](#recording) | 16 MiB | The recording is stale (`unreadable`). |

The config file, a prompt template file, and one line of a cases file can have at most 64 nested levels of
lists and mappings. The file, or the line, is the first level. More levels are an error (exit 2).

## Config file

In a git checkout, a symbolic link in the path of the config file must not leave the checkout. Such a link is
an error (exit 2), because a pull request can add it. This is the rule for the file and for the folders above
it. `record` and `check --write-scores` have a [stricter rule](#evalpin-record) for the folders.

This small config is complete. It needs no API key. The other examples on this page use it.

<!-- example: config small -->
```yaml
version: 1

providers:
  demo:
    type: fake
    rules:
      - match: "2+2"
        reply: "4"
    default_reply: unknown

suites:
  - name: math
    provider: demo
    model: fake-1
    params:
      temperature: 0
    prompt: prompts/math.yaml
    cases: cases/math.jsonl
    graders:
      - id: exact-answer
        type: exact
        gate:
          min: 0.5
```

This config shows every key. The prices are examples. Use the real prices of your provider.

<!-- example: config full -->
```yaml
version: 1

providers:
  demo:
    type: fake
    rules:
      - match: "2+2"
        reply: "4"
    default_reply: unknown
  openai:
    type: openai-compatible
    base_url: https://api.openai.com/v1
    api_key_env: OPENAI_API_KEY   # the name of the variable, not the key
    prices:
      your-model:
        input_per_mtok: 0.10
        output_per_mtok: 0.50
      your-judge:
        input_per_mtok: 1.00
        output_per_mtok: 4.00

live:
  max_cost_usd: 0.50
  max_calls: 200
  retries: 3
  timeout_s: 30

suites:
  - name: math
    provider: openai
    model: your-model
    params:
      max_completion_tokens: 2000
    prompt: prompts/math.yaml
    cases: cases/math.jsonl
    graders:
      - id: exact-answer
        type: exact
        options:
          strip: true
          casefold: true
          collapse_whitespace: true
        gate:
          min: 0.7
          max_drop: 0.05
      - id: has-answer
        type: contains
        options:
          casefold: true
        gate:
          min: 0.9
          max_drop: 0.05
      - id: shows-total
        type: regex
        options:
          pattern: 'total: [0-9]+'
          mode: search
          flags: [ignorecase]
        gate:
          min: 0.9
          max_drop: 0.05
      - id: no-password
        type: regex
        options:
          pattern: 'password'
          mode: search
          flags: [ignorecase]
        gate:
          max: 0
      - id: clear
        type: llm-rubric
        provider: openai
        model: your-judge
        params:
          max_completion_tokens: 2000
        options:
          rubric: The reply shows each step of the calculation.
          scale: 5
          pass_at: 4
        gate:
          min: 0.6
          max_drop: 0.1
```

### YAML rules

The config and the prompt templates are YAML files. evalpin is stricter than usual YAML. Each of
these items is an error (exit 2):

- An unknown key, or the same key two times. If the unknown key is similar to a valid key, the error
  shows the valid key: ``did you mean `graders`?``.
- An anchor, an alias, a merge key (`<<`), or a tag such as `!!str`.
- An unquoted `yes`, `no`, `on`, `off`, `y`, or `n`. Write `true` or `false`, or quote the word.
- An unquoted date.
- A number in a form such as `010`, `0x10`, `1_000`, `1e-3`, or `.inf`. Write a plain decimal
  number, such as `0.001`.
- A key that is not text. Quote a key such as `"1"`.

evalpin does not convert types. The text `"5"` is not a number.

### Top level

<!-- fields: Config -->
| Key | Required | Rule |
|-----|----------|------|
| `version` | Yes | The integer 1. |
| `providers` | Yes | A map from provider id to [provider](#providers). |
| `live` | No | The [limits of `record`](#live). |
| `suites` | Yes | A list of one or more [suites](#suites). |

### Names

| Name | Characters | Maximum length |
|------|------------|----------------|
| Provider id | `a` to `z`, `0` to `9`, `_`, `-`. It starts with a letter. | 40 |
| Suite name, grader id | `a` to `z`, `0` to `9`, `-`. It starts with a letter. | 40 |
| Case id | `a` to `z`, `0` to `9`, `_`, `-`. It starts with a letter or a digit. | 80 |

Each suite name is unique in the config, each grader id in its suite, and each case id in its file.
A suite name, a grader id, or a case id must not be a device name of Windows, such as `con`, `nul`,
or `com1`.

### Providers

The key `type` selects the provider: `fake` or `openai-compatible`.

**`fake`** gives scripted replies. It uses no network and costs nothing.

<!-- fields: FakeProviderConfig -->
| Key | Required | Rule |
|-----|----------|------|
| `type` | Yes | `fake` |
| `rules` | No | A list of rules. Default: an empty list. |
| `default_reply` | No | The reply when no rule matches. Default: `fake reply`. |

<!-- fields: FakeRule -->
| Key of a rule | Required | Rule |
|---------------|----------|------|
| `match` | Yes | The rule matches when the last `user` message contains this text. A line end CRLF is equal to LF, and an accent can be a separate character or not. |
| `reply` | Yes | The reply. The first rule that matches gives it. |

**`openai-compatible`** sends each request to `<base_url>/chat/completions`.

<!-- fields: OpenAICompatibleProviderConfig -->
| Key | Required | Rule |
|-----|----------|------|
| `type` | Yes | `openai-compatible` |
| `base_url` | Yes | An `http` or `https` URL. It has no user name, password, query, or fragment. |
| `api_key_env` | Yes | The name of the environment variable that holds the API key. Do not write the key here. |
| `prices` | No | A map from model name to price. `record` needs the price of each model that it calls. |

<!-- fields: ModelPrice -->
| Key of a price | Required | Rule |
|----------------|----------|------|
| `input_per_mtok` | Yes | USD for 1 million input tokens. 0 or more. |
| `output_per_mtok` | Yes | USD for 1 million output tokens. 0 or more. |

Rules for the API key:

- Only `record` reads the variable. `check` does not read it.
- `record` sends the key only to `api.openai.com`, `localhost`, and `127.0.0.1`. To permit more
  hosts, put their names in the environment variable `EVALPIN_ALLOWED_HOSTS`. Put a comma between two
  names. The config cannot permit a host.
- An `http` URL is an error for a host that is not a loopback host. `record` uses `http` only with
  `localhost` and `127.0.0.1`.
- The key must contain only printable ASCII characters and no space.
- `record` does not write a recording that contains the key (exit 2).

`record` does not read proxy variables such as `HTTPS_PROXY`, and it does not follow redirects.

### Live

These limits apply to `record` only. [Cost and the spend cap](spend-cap.md) has an example with numbers.

<!-- fields: LiveConfig -->
| Key | Required | Rule |
|-----|----------|------|
| `max_cost_usd` | No | The spend cap of one run in USD. More than 0. `--max-cost` replaces it. |
| `max_calls` | No | The call cap of one run. 1 or more. Default: 1000. `--max-calls` replaces it. |
| `retries` | No | The number of [retries](#retries) after a failed attempt. 0 to 10. 0 turns them off. Default: 3. |
| `timeout_s` | No | The maximum time of one call in seconds. More than 0, and not more than 2147483 (24 days). Default: 60. |

A run that calls an `openai-compatible` provider needs all these items. If one is missing, `record`
makes no call (exit 2). With `--dry-run`, the spend cap, the API key, and a permitted
host are not necessary.

- A spend cap.
- `max_tokens` or `max_completion_tokens` in `params` of the suite and of each judge, 1 or more. If both are set,
  the cost calculation uses the larger number.
- A price for the model.
- An API key, and a host that can get it.

The worst-case cost of a call is the sum of two products:

- Input tokens multiplied by the input price. The number of input tokens is the UTF-8 bytes of all
  messages, plus 16 for each message, plus 16. If `params` has `response_format`, its bytes also count.
- The output limit multiplied by the output price.

The number of input tokens is an assumption, and it is usually too high. A provider can add its own text to each
request, or count the tokens in a different way. Then a call with a short prompt can cost more than this worst case.

Before the first call, `record` adds the worst-case costs of all calls. If the sum is above the cap,
it makes no call (exit 4). Before each call, it adds the worst case of that call to the cost until
then. If the result is above the cap, it stops (exit 4).

The spend cap needs a provider that obeys the output limit. If a provider ignores the limit, one
call can cost more than the cap.

#### Retries

After HTTP 429 or a 5xx error, `record` waits and makes the call again. HTTP 501 is an exception. The waits are 2, 4,
8, 16, and then 30 seconds. `record` does not use the header `Retry-After`. After each other error, for example
HTTP 401, a timeout, or a failed connection, the run stops with exit 5.

- A retry can cost money. An attempt with a 5xx error adds its worst-case cost, because the provider can bill it. An
  attempt with HTTP 429 adds 0.
- A timeout or a failed connection also adds the worst-case cost of the call. `record` cannot know if the provider got
  the request.
- The highest possible cost at the start does not include retries. But the two caps apply to all attempts together.
  `record` looks at them before each wait. If a cap does not permit the next attempt, the run stops at once (exit 4).
- To turn retries off, set `retries: 0`.

### Suites

<!-- fields: SuiteConfig -->
| Key | Required | Rule |
|-----|----------|------|
| `name` | Yes | The [name](#names) of the suite. |
| `provider` | Yes | An id from `providers`. |
| `model` | Yes | The name of the model. |
| `params` | No | The [parameters](#params) of the request. Default: none. |
| `prompt` | Yes | The path of the [prompt template](#prompt-template). |
| `cases` | Yes | The path of the [cases file](#cases-file). |
| `graders` | Yes | A list of one or more [graders](#graders). |

The two paths are relative to the config directory, with `/` as the separator. The file must exist
in the config directory. A path that leaves this directory is an error, also through a symbolic link.

### Params

evalpin sends the `params` of the config and adds no default. It normalizes their text and numbers as
it does for the [request key](#canonical-json).

- evalpin sets `model` and `messages`, so `params` must not contain them.
- evalpin does not support these parameters: `stream`, `n`, `tools`, `tool_choice`, `functions`,
  `service_tier`, `web_search_options`, `prediction`, `audio`, `modalities`.
- `temperature` and `top_p` are numbers. `max_tokens`, `max_completion_tokens`, and `seed` are
  integers.
- `max_tokens` and `max_completion_tokens` are two names for the output limit. Your provider decides which one it
  accepts. OpenAI [says](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/)
  that `max_tokens` is deprecated, and that some of its models that think before they answer refuse it. A
  different provider can know only `max_tokens`. Look in the docs of your provider before the first call: a provider
  can ignore a name that it does not know, and then the spend cap does not hold.
- With `max_completion_tokens`, the limit of OpenAI includes the tokens that a model uses to think. If the limit is too
  low, the reply can be empty, and you pay for the call.
- Some models that think refuse `temperature` and `top_p` (HTTP 400). Then remove them.
- An integer is not more than 9007199254740991 (2^53 - 1), and not less than the negative of it.
- evalpin does not check other parameters. If the provider bills one of them separately, the spend
  cap does not include that cost.

### Graders

A grader gives each case a score from 0 to 1. The score of a grader in a suite is the mean of these
scores, rounded to 4 decimal places. A half is rounded up. So one wrong case in 20,000 gives 1.0000, and
one reply with the score 1 in more than 20,000 cases gives 0.0000.

The key `type` selects the grader: `exact`, `contains`, `regex`, or [`llm-rubric`](#llm-rubric). The first three
types have the same keys, and they do not call a model. Use one of them as the main gate if you can.

<!-- fields: ExactGraderConfig ContainsGraderConfig RegexGraderConfig -->
| Key | Required | Rule |
|-----|----------|------|
| `id` | Yes | The [id](#names) of the grader. |
| `type` | Yes | `exact`, `contains`, or `regex` |
| `options` | Only for `regex` | The options of the grader. |
| `gate` | No | The [gate](#gate). With no gate, `check` prints the score and it cannot fail. |

`exact` and `contains` compare the reply with `expected` of the case. No grader changes Unicode forms.

**`exact`** gives 1 when the reply and `expected` are equal, and 0 when they are not equal. It
applies the options to both texts, in the order of this table.

<!-- fields: ExactOptions -->
| Option | Default | Effect |
|--------|---------|--------|
| `strip` | `true` | Removes white space at the start and at the end. |
| `collapse_whitespace` | `false` | Changes each group of white space to one space. |
| `casefold` | `false` | Ignores upper case and lower case. |

**`contains`** gives 1 when `expected` is a part of the reply, and 0 when it is not. White space
counts in both texts.

<!-- fields: ContainsOptions -->
| Option | Default | Effect |
|--------|---------|--------|
| `casefold` | `false` | Ignores upper case and lower case. |

**`regex`** gives 1 when the pattern matches the reply, and 0 when it does not. It does not use `expected`.

<!-- fields: RegexOptions -->
| Option | Default | Effect |
|--------|---------|--------|
| `pattern` | None. You must write it. | A regular expression with the [syntax of Python](https://docs.python.org/3/library/re.html). It has 1 to 200 characters. Its syntax depends on your version of Python. In YAML, put it in single quotes. |
| `mode` | `search` | `search` finds the pattern anywhere in the reply. With `fullmatch`, the pattern must match the complete reply. |
| `flags` | `[]` | A list of `ignorecase`, `multiline`, and `dotall`. |

Some patterns are very slow, for example `(a+)+$`. So evalpin runs each `regex` grader in a separate process
with these limits:

- 2 seconds of CPU time for each reply
- 60 seconds of CPU time for all replies of the grader
- 180 seconds of clock time
- 1 GiB of memory. macOS can ignore this limit.

evalpin sets no such limits on Windows. There, the process has only one limit: 60 seconds of clock time.

A pattern that is not valid or goes above a limit is exit 2. It never gives a score. A pattern that is near a
limit can pass on one computer and fail on a different one, so use a simple pattern.

`check` also compares the replies that changed with the replies on the base branch. If a pattern goes above a
limit there, `check` prints a notice. The result does not change.

### llm-rubric

**`llm-rubric`** asks a second model, the judge, to grade each reply with your rubric. `record` calls the judge
and writes its answer to a recording. `check` reads the score from that recording, and it calls no model.
[Write a rubric](write-a-rubric.md) shows how to make one, with an example.

<!-- fields: LlmRubricGraderConfig -->
| Key | Required | Rule |
|-----|----------|------|
| `id` | Yes | The [id](#names) of the grader. |
| `type` | Yes | `llm-rubric` |
| `provider` | Yes | The id of the provider of the judge. The suite gives no default. |
| `model` | Yes | The model of the judge. The suite gives no default. |
| `params` | No | The [parameters](#params) of the request to the judge. Default: none. |
| `options` | Yes | The options of the grader. |
| `gate` | No | The [gate](#gate). With no gate, `check` prints the score and it cannot fail. |

<!-- fields: LlmRubricOptions -->
| Option | Required | Rule |
|--------|----------|------|
| `rubric` | Yes | The text that tells the judge what a good reply is. It must not be empty. |
| `scale` | No | The best score. The judge gives an integer from 1 to this number. 2 to 10. Default: 5. |
| `pass_at` | No | The lowest grade that passes, from 2 to `scale`. With it, the score of a case is 1 or 0. Default: none. |

For the grade n, the score of a case is `(n - 1) / (scale - 1)`. With the scale 5, the possible scores are 0,
0.25, 0.5, 0.75, and 1.

With `pass_at`, the score is 1 if the grade is `pass_at` or higher, and 0 if it is lower. With `scale: 5` and
`pass_at: 4`, the grades 4 and 5 give 1, and the grades 1 to 3 give 0. So the score of the grader is the part of the
replies that pass. The output shows the grade and the limit, for example `3/5 (pass_at 4)`.

The judge gets the rubric, and these texts as JSON data:

- `input`: the last `user` message of the request. The judge does not see the system prompt or the messages before
  the last one. If the rubric needs a rule from the system prompt, write the rule in the rubric.
- `expected`: the `expected` text of the case, if the case has one.
- `reply`: the reply to grade.

> These texts go to the host of the judge. If the suite and the judge have different providers, the second company
> also gets the data of your cases.

The answer of the judge must be one JSON object with the key `score`. A code fence around the object is permitted.
Each other answer has no valid score, for example a refusal, or a text that the output limit cut:

- The provider can bill an answer that has no text, for example a refusal, or a text that evalpin cannot store. Then
  the text of the recording is empty, and the warning has the reason. This is an answer with no valid score too.
- An answer with no valid score is never the score 0. The grade is stale, and `check` stops with exit 3.
- `record` writes the answer, continues with the other grades, and stops with exit 5 at the end. It does not write
  the score file. After 3 such answers of one judge, one after the other, it stops at once.
- A new run asks the judge again, and you pay again. It makes these grades last. If the answer stays the same,
  remove the case, or change the rubric. A changed rubric, model, or param makes all grades of the grader stale, so you
  then pay for each of them again. The message says what to do first, and this depends on the cause:

  | Cause | First step |
  |-------|------------|
  | The output limit cut the answer (`finish_reason` is `length`). | Increase the output limit in the `params` of the grader. |
  | The answer has no text. | If the judge thinks before it answers, increase the output limit. If not, use a different judge model. |
  | The answer is not one JSON object. | Set `response_format` in the `params` of the grader to `{type: json_object}` if the server knows it, or use a different judge model. |
  | The answer is a copy of the reply. | Read the reply. It can be an attempt to influence the judge. |
  | The score is not correct, or a key is there two times. | Use a different judge model. |

- The provider can refuse the request for one grade with HTTP 400, for example because of a filter. This costs
  nothing and gives no recording. `record` shows a warning, continues with the next grade, and stops with exit 5 at
  the end. If the message names a param, for example `temperature`, correct the `params` of the grader. If not, remove
  the case, or change the rubric. After each other error of the provider, the run stops as [for a reply](#retries).
- An answer that is equal to the graded reply has no valid score, because a weak judge can repeat the reply. So do
  not use this grader for a prompt that itself gives an object with a `score`.
- Some providers can make sure that the answer is JSON. For OpenAI, add `response_format: {type: json_object}` to
  `params`.

**A text in the data can give an order to the judge.** The author of a case can write any text in `input` and
`expected`, and can make the model give any reply. evalpin sends these texts as data and tells the
judge that they are not instructions. This does not stop each text that convinces a model. Read the cases and the
replies of a pull request, and do not use a judge as the only gate.

A change of the rubric, the scale, or the judge makes all grades of the grader stale. It also changes the
[fingerprint](#grader-fingerprint) of the grader, so [`max_drop` does not apply](#gate) in that pull request. Change the
grader and the prompt in two pull requests.

The judge does not see `pass_at`. So a change of `pass_at` makes no recording stale, and it costs nothing: run
`evalpin check --write-scores` to write the new scores. But it changes the fingerprint of the grader too. The
warning about the changed grader shows the old and the new value, also if a different part of the grader changed:
`grader changed (params; pass_at: was 4, now 2)`. With a new scale, it shows both limits as
`was 4 of 5, now 4 of 10`. If a different part changed, evalpin finds the old value with one recorded grade on the
base branch. If this grade is missing or does not fit, the warning says that the old value is not known. But if the pull
request also removes `pass_at`, no text shows the removal then. This can make the gate weaker too: the grade 3 of 5 gives
0 with `pass_at: 4`, and 0.5 without it.

Update evalpin in CI before you use `pass_at`. A version that does not know it stops with exit 2.

#### Gate of a judge

We did not measure the noise of a judge, so this page recommends no value for `min` or `max_drop`. These facts help
you to find your own values:

- **The size of a step.** If the grade of one case changes by 1 point, the score changes by `1 / (n * (scale - 1))`,
  where n is the number of cases. With 20 cases and the scale 5, this is 0.0125. If one case falls from the best
  grade to the worst, the score falls by 1/n, which is 0.05. So a `max_drop` below 0.0125 fails after 1 point.
  With `pass_at`, the smallest step is 1/n.
- **Only recorded grades count.** `check` gives the same score each time. `record` does not ask the judge again for
  a grade that is fresh.
- **New grades can move the score with no better or worse reply.** You get new grades after a new reply, a
  different question or `expected` text, a different judge or rubric, and `record --all`.
- **To see the noise of your judge,** commit the recordings. Delete only the files of the grades, which are
  `.evalpin/recordings/<suite>/*.<grader id>.json`. Then run `evalpin record` and `evalpin check --base-ref HEAD`.
  The replies stay, so only the judge can cause a changed grade. Do this two or three times. It costs money.

### Gate

<!-- fields: Gate -->
| Key | Required | Rule |
|-----|----------|------|
| `min` | No | The gate fails when the score is below this value. An equal score passes. |
| `max_drop` | No | The gate fails when the score dropped by more than this value from the base branch. An equal drop passes. |
| `max` | No | The gate fails when the score is above this value. An equal score passes. It must not be below `min`. |

Each value is from 0 to 1 with a maximum of 4 decimal places.

Use `max: 0` with a `regex` grader for a text that no reply must contain. The grader `no-password` in the
[full example](#config-file) shows it: the gate fails if one reply contains the word. The
[rounding of a score](#graders) can hide one such reply in more than 20,000 cases. For more cases, make several suites.

Update evalpin in CI before you use `max`. A version that does not know `max` stops with exit 2, because of
the key in the config and of `max_e4` in the score file.

`check` gets the base score from `.evalpin/scores.json` on the base branch. It uses the first of these
refs that is set:

1. The value of `--base-ref`.
2. `origin/` and the value of the environment variable `GITHUB_BASE_REF`. GitHub Actions sets this
   variable for a pull request.

`check` finds the commit of the base ref one time. All comparisons use that commit:

- `origin/<branch>` is only the remote branch `refs/remotes/origin/<branch>`. A tag or a local branch
  with the name `origin/<branch>` has no effect.
- Each other name must have one meaning. If, for example, a tag and a branch have the same name, the
  result is exit 2. The message gives the full names. Use one of them, such as `refs/heads/v1`.
- In CI, write `origin/main`, not `main`. The clone can have no local branch `main`, and then `main` can be
  a tag.
- A full commit id is always that commit.
- If the base ref is the same commit as HEAD, `check` prints a notice. Then it compares only
  uncommitted changes. A run after a push to the base branch has this condition.

`check` does not run `git fetch`, and it does not let `git` use the network. If the ref is not in the
clone, the result is exit 2. In GitHub Actions, use `fetch-depth: 0` for the checkout.

A partial clone does not have all files of the base commit. If `check` needs one that is missing, the
result is exit 2. Use a clone with no filter. In `actions/checkout`, the inputs `filter` and
`sparse-checkout` both make a partial clone. To get the missing files in a clone that you have, run
`git fetch --refetch --no-filter origin` (git 2.36 or later) before `check`.

`check` cannot compare the scores in these conditions. It prints a notice or a warning, and it
does not apply `max_drop`:

- There is no base ref.
- The base branch has no score file, or the file has no score for this grader.
- The type or an option of the grader is different on the base branch. For a judge, this is also a different
  provider, `model`, or `params`.

## Prompt template

<!-- example: prompt -->
```yaml
messages:
  - role: user
    content: "Answer briefly. {{ question }}"
```

<!-- fields: PromptTemplate -->
| Key | Required | Rule |
|-----|----------|------|
| `messages` | Yes | A list of one or more messages. |

<!-- fields: PromptMessage -->
| Key of a message | Required | Rule |
|------------------|----------|------|
| `role` | Yes | `system`, `user`, or `assistant` |
| `content` | Yes | A [Jinja](https://jinja.palletsprojects.com/) template. It gets the `vars` of the case. |

- A variable that is not in `vars` is an error (exit 2). A variable that the template does not use is
  not an error.
- The template runs in a sandbox. It cannot load other files, so `include`, `import`, and `extends`
  do not work.
- The filter `random` and the functions `lipsum`, `cycler`, and `joiner` are not available. They can
  give a different text in each run.
- `range` gives a maximum of 100000 items.
- A template can print text, numbers, booleans, `none`, lists, and maps. Other objects are an error.
- Jinja keeps the line break at the end of the text and the spaces around blocks.

evalpin normalizes the rendered text: `\r\n` becomes `\n`, and the text gets the Unicode form NFC. The
provider gets the normalized text.

## Cases file

The file has one JSON object on each line (JSON Lines). evalpin ignores empty lines. The file has one
or more cases.

<!-- example: cases -->
```json
{"id": "q-1", "vars": {"question": "2+2?"}, "expected": "4"}
{"id": "q-2", "vars": {"question": "3+3?"}, "expected": "6"}
```

<!-- fields: Case -->
| Key | Required | Rule |
|-----|----------|------|
| `id` | Yes | The [id](#names) of the case. It is also the name of the recording file. |
| `vars` | Yes | A JSON object with the variables of the prompt template. |
| `expected` | For `exact` and `contains` | The expected text. With a `contains` grader in the suite, it must not be empty. |

These items are errors (exit 2): an unknown key (the error shows a similar valid key), the same key two times
in an object, a number that is not finite, and more than 64 nested levels.

## Recording

`evalpin record` writes one recording for each case, and one for each grade of a [judge](#llm-rubric). This is
`.evalpin/recordings/math/q-1.json` of the example:

<!-- example: recording -->
```json
{
  "cost_usd": 0,
  "evalpin_version": "0.2.0",
  "format_version": 1,
  "key_material": {
    "base_url": null,
    "fake": {
      "default_reply": "unknown",
      "rules": [
        {
          "match": "2+2",
          "reply": "4"
        }
      ]
    },
    "key_version": 1,
    "kind": "completion",
    "messages": [
      {
        "content": "Answer briefly. 2+2?",
        "role": "user"
      }
    ],
    "model": "fake-1",
    "params": {
      "temperature": 0
    },
    "provider_type": "fake"
  },
  "request_key": "sha256:c8dfe85758681f8a930cbb58522cd093d0bfef2b155e5c974fd9e99515497674",
  "response": {
    "finish_reason": "stop",
    "model": "fake-1",
    "text": "4"
  },
  "usage": {
    "input_tokens": 3,
    "output_tokens": 1
  }
}
```

<!-- fields: Recording -->
| Field | Type | Content |
|-------|------|---------|
| `cost_usd` | Number, 0 or more | The cost of the call from `usage` and your prices. If `usage` is `null`, it is the worst-case cost. |
| `evalpin_version` | Text | The version that wrote the file. `check` ignores it. |
| `format_version` | Integer | 1 |
| `key_material` | Object | The [key material](#key-material) of the request. |
| `request_key` | Text | The [request key](#request-key). |
| `response` | Object | The reply. See the next table. |
| `usage` | Object or `null` | The tokens. `null` if the provider gave no correct token counts. |

<!-- fields: RecordedResponse -->
| Field of `response` | Type | Content |
|---------------------|------|---------|
| `finish_reason` | Text or `null` | The reason from the provider, such as `stop` or `length`. |
| `model` | Text or `null` | The model name from the provider. It can be different from the name in the config. |
| `text` | Text | The reply of the model. The graders read this field. |

<!-- fields: RecordedUsage -->
| Field of `usage` | Type | Content |
|------------------|------|---------|
| `input_tokens` | Integer, 0 or more | `prompt_tokens` of the provider. |
| `output_tokens` | Integer, 0 or more | `completion_tokens` of the provider. |

The keys are sorted, and the indent is 2 spaces. The file has no time, so a second recording of the
same reply gives the same bytes.

`check` finds one of these conditions for each recording:

| Condition | Cause |
|-----------|-------|
| Fresh | The request key of the file is the key of the request that your files give now. |
| `MISSING` | There is no file for the case or the grade. |
| `STALE`: `request changed` | The key is different. `check` prints the changed fields. |
| `STALE`: `file edited by hand` | `request_key` is not the key of `key_material` in the file. |
| `STALE`: `key_version changed` | Another version of the key rules wrote the file. |
| `STALE`: `no valid grade` | The recorded answer of a [judge](#llm-rubric) has no valid score. |
| `STALE`: `unreadable` | The file is not valid, it is [too large](#files-of-a-project), or it has another `format_version`. |

`record` makes a call for each recording that is not fresh, and it writes a new file.

> A recording has no signature. `check` cannot see that a person changed `response`. It finds such a
> change only when a score changes. Read each change in `.evalpin/` before you merge.
>
> For the answer of a judge, this is more difficult to see. [Changed grades](#changed-grades) shows how to check it.

## Score file

`evalpin record` writes `.evalpin/scores.json` from the recordings. This is the file of the example:

<!-- example: scores -->
```json
{
  "evalpin_version": "0.2.0",
  "format_version": 1,
  "suites": {
    "math": {
      "metrics": {
        "exact-answer": {
          "case_count": 2,
          "gate": {
            "min_e4": 5000
          },
          "grader_fingerprint": "sha256:21468f42b541ae9167c3db020e66b704e5da96f646e60e2fba9c7deb902bd710",
          "score_e4": 5000
        }
      }
    }
  }
}
```

<!-- fields: ScoreFile -->
| Field | Type | Content |
|-------|------|---------|
| `evalpin_version` | Text | The version that wrote the file. `check` ignores it. |
| `format_version` | Integer | 1 |
| `suites` | Object | A map from suite name to suite. |

<!-- fields: SuiteEntry -->
| Field of a suite | Type | Content |
|------------------|------|---------|
| `metrics` | Object | A map from grader id to metric. |

<!-- fields: MetricEntry -->
| Field of a metric | Type | Content |
|-------------------|------|---------|
| `case_count` | Integer, 1 or more | The number of cases. |
| `gate` | Object | The gate of the config. It is not in the file if the config has no gate value. |
| `grader_fingerprint` | Text | The [fingerprint](#grader-fingerprint) of the grader. |
| `score_e4` | Integer, 0 to 10000 | The score in units of 0.0001. The value 7500 is the score 0.7500. |

<!-- fields: GateEntry -->
| Field of `gate` | Type | Content |
|-----------------|------|---------|
| `max_drop_e4` | Integer, 0 to 10000 | `max_drop` in units of 0.0001. It is in the file only if the config sets it. |
| `max_e4` | Integer, 0 to 10000 | `max` in units of 0.0001. It is in the file only if the config sets it. |
| `min_e4` | Integer, 0 to 10000 | `min` in units of 0.0001. It is in the file only if the config sets it. |

All numbers in this file are integers. The keys are sorted, and the indent is 2 spaces.

- `check` calculates the scores again and compares them with the file. A difference in a suite, a
  metric, or a field of a metric is exit 3. A score file that is missing is also exit 3.
- `check --write-scores` writes the calculated scores to the file, and it does not compare them with the
  old ones. Use it after a change of a grader or a gate. It makes no call and needs no API key. The gate
  applies as usual, and a gate that fails does not stop the write. A run with exit 2 does not change the
  file.
- Do not use `--write-scores` in a CI job. The job then does not find a score file that is wrong.
- `check` does not compare a suite that has a stale or missing recording, because it has no scores.
  `--write-scores` keeps the old scores of this suite.
- evalpin writes the file only when one of the compared fields changes. If not, the bytes stay the
  same, with the old `evalpin_version`.
- With `--suite`, the entries of the other suites stay. An entry goes when its suite is not in the
  config.
- A file that is not valid, or that has another `format_version`, is exit 2 in `check`. `record` and
  `check --write-scores` replace a file that is not valid if they have scores for all suites. They never
  replace a file with another `format_version`.

## Exit codes

| Code | Name | Command | Cause |
|------|------|---------|-------|
| 0 | `OK` | `init`, `check`, `record`, `ui` | `check` found no problem, `init` or `record` finished, or you closed the app of `ui`. `record` and `ui` do not apply the gate. |
| 1 | `GATE_FAILED` | `check` | A score is below `min` or above `max`, or it dropped by more than `max_drop`. |
| 2 | `USAGE_ERROR` | `init`, `check`, `record`, `ui` | You can correct the problem. See the list below. |
| 3 | `STALE` | `check` | A recording is stale or missing, or the score file does not match the recordings. Do the step after `next:` in the output, and commit the result. |
| 4 | `BUDGET_EXCEEDED` | `record` | The worst-case cost is above the spend cap, or the run reached the spend cap or the call cap. With `--all`: the call cap is below the number of cases and grades. |
| 5 | `PROVIDER_ERROR` | `record` | A call failed, also after its [retries](#retries), or evalpin cannot store the reply. A reply cannot be stored if it has a lone surrogate (one half of a character). A low output limit can cause this. |
| 70 | `INTERNAL_ERROR` | `init`, `check`, `record`, `ui` | evalpin has a bug. The message shows where to report it. Add the output of `--verbose` to your report. |
| 130 | None | `init`, `check`, `record`, `ui` | You stopped the run with Ctrl-C. For `ui`, this is possible only before the app opens. |

If more than one condition occurs, evalpin uses the first code in this order: 2, 70, 5, 4, 3, 1, 0.
For example, if one suite is stale and another suite fails its gate, the code is 3. The output shows
both problems.

Causes of exit 2:

- The command line, the config, a prompt template, or a cases file is not correct.
- A template does not render for a case.
- The base ref is not found or is ambiguous, a file of the base commit is not in the clone, or `git`
  fails.
- The score file of the project or of the base branch is not valid, or has another `format_version`.
- A symbolic link in the path of `--config` leaves the git checkout. See [Config file](#config-file).
- A path under `.evalpin/` is a symbolic link.
- `check` cannot write the file of `--report-md` or `--report-json`, or its path has a [symbolic link](#report).
- The file of `--report-md` or `--report-json` is a file of the project: the config, a prompt or cases file of
  a suite, or a file in `.evalpin/`. The file does not change.
- A live run does not have all [necessary items](#live).
- A request or a reply contains the API key.
- `check` or `record` cannot write to the standard output, for example because the disk is full.
- `record` or `check --write-scores` cannot write a file, or a folder in the path of `--config` is a
  [symbolic link](#evalpin-record).
- The config, a prompt template, a cases file, or the messages of a case are larger than their
  [limit](#files-of-a-project).
- The pattern of a [`regex`](#graders) grader is not valid, or goes above a limit on a reply of this run.
- `init` cannot make the files. See [`evalpin init`](#evalpin-init).
- `ui` cannot start. See [`evalpin ui`](#evalpin-ui).

After exit 4, exit 5, or Ctrl-C, the complete recordings stay, and the score file does not change. Run
`evalpin record` again to continue. It makes calls only for the other cases.
After a stop with `--all`, the recordings that the run did not reach are the old ones. Then there are two ways:

- Run `evalpin record` to continue with the stale and missing cases. It keeps the old recordings that are fresh.
- Run `evalpin record --all` to start again. It makes each call again, also for the recordings that are new.

If the system stops the process in the middle of a write, a temporary file can stay, for example
`.evalpin/recordings/math/.q-1.json.0123456789abcdef.tmp`. evalpin does not read it, and each recording is still
complete. Delete this file, so that you do not commit it.

The provider can give no reply text for a case at each run, for example because of a refusal. Then `record`
stops at this case each time (exit 5), and the provider can bill each call. Remove the case, move it to the end of the
cases file, or change the prompt. If the output limit ended the answer (`finish_reason` is `length`), increase the
limit in the `params` of the suite.

The message after an error names the first step. Look at the cost before you do it: a changed prompt, model, or param
makes all recordings of the suite stale, and a changed `base_url` makes all recordings of the provider stale. The next
run then makes a new call for each of them. `evalpin record --dry-run` shows the number of calls and the highest
possible cost. If you only remove or move a case, the other recordings stay fresh.

## Request key

The request key decides if a recording is fresh. `check` builds the key material from your files,
calculates the key, and compares it with the key in the recording.

The current `key_version` is 1. A change to the rules in this section is a change of `key_version`. It
makes every recording stale, and the [changelog](../CHANGELOG.md) lists it under **Breaking**.

The file [`tests/vectors/request_key_v1.json`](../tests/vectors/request_key_v1.json) has examples of
key material with the canonical JSON and the key. The expected values come from the rules below, not
from evalpin code. The file also has examples that evalpin refuses.

The script [`scripts/make_key_vectors.py`](../scripts/make_key_vectors.py) makes this file again from the rules. It
uses only the standard library of Python and no evalpin code, so you can read it as a second implementation.

### Key material

| Field | Type | Content |
|-------|------|---------|
| `key_version` | Integer | 1 |
| `kind` | Text | `completion`, or `grading` for a call to a [judge](#llm-rubric). |
| `provider_type` | Text | The `type` of the provider. |
| `base_url` | Text or `null` | The normalized `base_url`. `null` for `fake`. |
| `model` | Text | `model` of the suite or of the judge. |
| `params` | Object | `params` of the suite or of the judge. An empty object if there are none. |
| `object_params` | Object | Only if a param contains an object: the [order of its keys](#order-of-keys-in-params). |
| `messages` | List | The rendered messages. Each item has `role` and `content`. |
| `grader` | Object | Only for `grading`: `type`, and `template_version`, the version of the text around the rubric. |
| `fake` | Object | Only for `fake`: `default_reply` and `rules`. Each rule has `match` and `reply`. |

The normalized `base_url` has the scheme and the host in lower case. It has no default port (80 for
`http`, 443 for `https`) and no `/` at the end. An IPv6 address keeps its brackets, as in `http://[::1]:8080/v1`.

These values are not in the key material, so a change of them makes no recording stale:

- The API key, `api_key_env`, the prices, and all values of `live`.
- The provider id, the suite name, and the case id. The last two are in the path of the recording, so a
  new name gives a missing recording.
- `expected`, the graders, and the gates. A change of one of them can change the score file. Then run
  `evalpin check --write-scores`. It makes no call. But a call to a [judge](#llm-rubric) contains the rubric and `expected` in its
  messages, so a change of one of these makes the grade stale.
- The version of evalpin and the time.

### Order of keys in `params`

Rule 5 of the canonical JSON sorts the keys of each object. But a model can follow the order in which it
gets the keys. For example, the reply can have its fields in the order of the properties in
`response_format`. So the key material also has this order.

`object_params` has one entry for each param that contains an object at any depth, also in a list. The
name is the name of the param. The value is a text: the JSON of the param as evalpin sends it. Canonical
JSON rules 1 to 4, 6, and 7 apply to this JSON, and its keys have the order of the config. This text is a
value of the key material, so all the rules then apply to it as to each other text.

For example, `metadata: {b: 1.0, a: x}` gives `"object_params":{"metadata":"{\"b\":1,\"a\":\"x\"}"}`.

If no param contains an object, the key material has no `object_params`. The order of the params
themselves is not in the key.

### Canonical JSON

evalpin writes the key material as JSON with these rules:

1. In all text and in all object keys, change `\r\n` to `\n`. All `\r` characters directly before a
   `\n` go. A different `\r` stays.
2. Change all text and all object keys to the Unicode form NFC.
3. Write a number with an integer value as an integer. So `1.0` and `1` give the same key, and `-0.0`
   is `0`.
4. Write all other numbers as `json.dumps` of Python writes them, for example `0.7` and `1e-05`.
5. Sort the keys of each object by Unicode code point. Do not change the order of a list.
6. Write no white space between the parts. The separators are `,` and `:`.
7. Escape only `"`, `\`, and the characters below U+0020. Write all other characters as they are.
8. Encode the text as UTF-8 with no byte order mark.

evalpin refuses a number that is not finite, a lone surrogate, and an object that has two equal keys
after rules 1 and 2 (exit 2).

The request key is `sha256:` and the SHA-256 of these bytes, in lower-case hexadecimal digits.

This is the canonical JSON of the recording above. It is one line.

<!-- example: canonical -->
```json
{"base_url":null,"fake":{"default_reply":"unknown","rules":[{"match":"2+2","reply":"4"}]},"key_version":1,"kind":"completion","messages":[{"content":"Answer briefly. 2+2?","role":"user"}],"model":"fake-1","params":{"temperature":0},"provider_type":"fake"}
```

To calculate the key with other tools, put this line in a file with no line break at the end. Then run
`sha256sum` on the file. The result is the `request_key` of the recording.

The provider gets the same values that the key contains. Rules 1 to 3 apply to the messages, to `model`,
and to `params` before evalpin sends them. The order of the keys in `params` stays as in the config.

### Grader fingerprint

The grader fingerprint shows if two scores come from the same grader. It is `sha256:` and the SHA-256
of the canonical JSON of this object:

<!-- example: fingerprint -->
```json
{
  "fingerprint_version": 1,
  "id": "exact-answer",
  "options": {
    "casefold": false,
    "collapse_whitespace": false,
    "strip": true
  },
  "type": "exact"
}
```

`options` has all options of the grader, also the ones that the config does not set. There is one exception:
`pass_at` is only there if the config sets it. For
[`llm-rubric`](#llm-rubric), it also has the provider, the model, and the `params` of the judge. The gate is not
in the fingerprint.
