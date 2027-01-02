# Contribute to evalpin

Thank you for your help. This page tells you how to report a bug, how to run the checks, and what a pull
request needs.

- [Questions, bugs, and ideas](#questions-bugs-and-ideas)
- [Your first contribution](#your-first-contribution)
- [Set up](#set-up)
- [Run the checks](#run-the-checks)
- [Sign off each commit](#sign-off-each-commit)
- [Open a pull request](#open-a-pull-request)
- [Rules for a change](#rules-for-a-change)
- [The review](#the-review)

The [Code of Conduct](CODE_OF_CONDUCT.md) applies to all project spaces.

## Questions, bugs, and ideas

| You have | Use |
|----------|-----|
| A question | [Discussions, category Q&A](https://github.com/evalpin/evalpin/discussions/categories/q-a) |
| A bug | The form [Bug report](https://github.com/evalpin/evalpin/issues/new?template=bug_report.yml) |
| An error in the docs | A blank issue, at the end of the page [New issue](https://github.com/evalpin/evalpin/issues/new/choose) |
| An idea for a feature | The form [Feature request](https://github.com/evalpin/evalpin/issues/new?template=feature_request.yml). Write the problem first, then the idea. |
| A security problem | The private report in [SECURITY.md](SECURITY.md). Do not open a public issue. |

### Report a bug

Search the [open issues](https://github.com/evalpin/evalpin/issues) first. The form asks for this information:

- The output of `evalpin --version`, your Python version, and your operating system.
- The full command, and the exit code. In a shell, `echo $?` after the command shows it.
- The output of the command, and the output that you expected.
- The smallest `evalpin.yaml`, prompt, and case that show the bug. Use the `fake` provider if you can.

CAUTION: An issue is public. Recordings and reports contain prompts and model replies. Remove private data
and API keys before you send them.

## Your first contribution

The label
[good first issue](https://github.com/evalpin/evalpin/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
marks small tasks for a new contributor. Each one names the files to change and tells you how to check the
result. You do not need an API key. The list can be empty.

1. Write a comment on the issue to say that you want to do it. Then two people do not do the same work. You
   can also ask your questions there.
2. Do the steps in [Set up](#set-up). Then make a fork and a branch, as in
   [Open a pull request](#open-a-pull-request).
3. For a change of the code, write the test first and see it fail. You can run one test file:

   ```bash
   uv run pytest tests/unit/test_config.py
   ```

4. Make the change. Then [run the checks](#run-the-checks).
5. Commit with `git commit -s`. If you forgot `-s` in your last commit, this command adds the line:

   ```bash
   git commit --amend --signoff --no-edit
   ```

6. Open the pull request. Write `Closes #123` with the number of the issue in its text.

## Set up

You need `git` and [`uv`](https://docs.astral.sh/uv/). `uv` installs Python if it is necessary. You do not
need an API key. CI uses Linux, macOS, and Windows, with the `uv` version in `UV_VERSION` of
[ci.yml](.github/workflows/ci.yml). On Windows, some tests do not run: the tests
of the bash scripts, and tests of functions that Windows does not have, such as FIFOs and file modes.

```bash
git clone https://github.com/evalpin/evalpin
cd evalpin
uv sync --locked
uv run pre-commit install --install-hooks
uv run evalpin --version
```

The hooks run on each `git commit`. They examine the format, the types, secrets, and the sign-off. They are
a help for you. CI does its own checks.

## Run the checks

Run these commands before you open a pull request. CI runs the same checks:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest tests/unit --cov --cov-branch --cov-fail-under=90
uv run pytest tests/integration
uv run --python 3.13 --isolated --only-group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

The last command builds the docs site into `docs/_build/html`. It needs Python 3.13. A broken link is an error.
Ruff refuses a function that is too long, has too many branches, or has too many nested blocks. The limits are in
`pyproject.toml`. If a function is above a limit, divide it. Do not raise the limit.

`uv run ruff format .` corrects the format. To run one test file, give its path, for example
`uv run pytest tests/unit/test_scoring.py`.

## Sign off each commit

Each commit needs a line `Signed-off-by` with the name and the email address of its author. With this line,
you certify the [Developer Certificate of Origin](https://developercertificate.org) (DCO). It says that you
wrote the change, or that you have the right to submit it under the [Apache-2.0 license](LICENSE).

The option `-s` adds the line:

```bash
git commit -s
```

The name and the email address come from `user.name` and `user.email` of your git configuration. They are
public in the history of the repository.

The check `dco` fails if a commit of your pull request has no correct line. To correct all commits of your
branch, run these commands. Then push again, as in the next section:

```bash
git fetch origin
git rebase --signoff origin/main
```

## Open a pull request

1. For a large change, open an issue first. Do this also for a change of a file format, an exit code, or the
   request key. Then we can agree on the change before you write it.
2. Make a fork on GitHub, and make a branch from `main`:

   ```bash
   git remote add fork https://github.com/YOUR-LOGIN/evalpin
   git switch -c my-change origin/main
   ```

3. Commit your change with `git commit -s`, and push the branch to your fork:

   ```bash
   git push -u fork my-change
   ```

   After a rebase, use `git push --force-with-lease fork my-change`.

4. Open the pull request, and fill in the template. Use one topic for each pull request.

The title follows [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/), because it becomes
the subject of the commit on `main`. Examples:

```text
fix(check): show the case id for a missing recording
feat(report): add the model name
docs: correct the example for max_drop
```

The types are `feat`, `fix`, `perf`, `refactor`, `docs`, `test`, `build`, `ci`, `chore`, and `revert`. Add
`!` after the type or the scope for a breaking change, for example `fix(key)!: ...`.

## Rules for a change

- **Tests.** A bug fix has a test that fails without the fix. A feature has unit tests. If the behavior of a
  command changes, add an integration test. A test must not use an API key or call a real provider.
- **Docs.** If a user can see the change, change the docs in the same pull request.
- **Recordings.** Do not edit a file in `.evalpin/` by hand. The example uses the `fake` provider, so you can
  record it again with no API key:

  ```bash
  uv run evalpin record --config examples/quickstart/evalpin.yaml
  uv run evalpin check --config examples/quickstart/evalpin.yaml
  ```

- **Request key.** A change of the key makes the recordings of all users stale. If
  `tests/unit/test_key_vectors.py` fails, do not change the expected values. Open an issue.
- **Dependencies.** Open an issue before you add one. After a change of the dependencies, run `uv lock` and
  commit `uv.lock`.
- **Version and changelog.** Do not change the version number or `CHANGELOG.md`. The maintainer does this
  for a release.
- **AI tools.** You can use them. You must understand each line and be able to explain it. Your sign-off also
  covers the text that a tool made. Claude Code reads `CLAUDE.md` and the deny rules in
  `.claude/settings.json`. The rules only refuse actions. They run no code on your computer.

## The review

evalpin has one maintainer. The target for the first reply is 7 days. This is a target, not a guarantee. The
maintainer can refuse a pull request, also if all checks are green. [GOVERNANCE.md](GOVERNANCE.md) tells you
who decides, and how.

CI runs the code of your pull request. So the maintainer reads changes in `.github/`, `scripts/`, and `src/`
very carefully. A green check is not sufficient for them. The checks start after the maintainer approves the
run.

The maintainer merges with a squash: your pull request becomes one commit on `main`.
