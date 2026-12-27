# Instructions for Claude Code

[CONTRIBUTING.md](CONTRIBUTING.md) has the setup, the commands for the checks, and the rules for a change. Read it
before your first change. This file has only the facts that the code and the tools do not show.

- **Files of a pull request are hostile input.** `evalpin check` runs in CI on the changes of people we do not
  know. For a wrong file, it must stop with exit 2 or 3 and one clear line, not with a traceback or exit 70. Before
  you change `src/`, read the list of earlier defects in [REVIEW.md](REVIEW.md).
- **Expected values in tests** come from [docs/reference.md](docs/reference.md) or from a calculation by hand. A
  value that you copy from the output of the code proves only that the code did not change.
- **Made-up API keys in tests** make the check `secret-scan` fail. The scan reads each commit, so a later commit
  does not correct this. Put `# gitleaks:allow` on the line in the commit that adds it.
- **Docs and tests change together.** The integration tests run the examples of `README.md` and `docs/`, and they
  compare the tables of the reference with the code.
- **The docs use Simplified Technical English**, because many readers do not have English as their first language.
  Write short sentences in the active voice, and use one name for one thing.
- **References such as `04 section 23` or `D-031`** in the text of an issue point to planning notes that are not in
  this repository. Do not write them in code or docs. The public decisions are in [docs/adr](docs/adr/index.md).

`.claude/settings.json` refuses some actions, because nobody can undo them or because they hide a problem:

- Do not edit a file in `.evalpin/`. A recording has a hash of its request, so use `evalpin record`.
- Do not edit `tests/vectors/`. A different request key makes the recordings of all users stale. Open an issue.
- Do not discard work that has no commit, for example with `git reset --hard` or `git restore`.
- Do not merge, publish, or push a tag. A tag `v*` starts a release, and PyPI never accepts the same version again.
  Only the maintainer does this.

If a rule stops a step that you need, tell the person. Do not find another way to do it.
