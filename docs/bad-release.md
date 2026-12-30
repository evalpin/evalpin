# If a release is bad

A release can have a serious defect. This page tells you how you see that, and what you change. The second part is the
procedure of the maintainer.

## How you see that a version is bad

- **The log of the installation.** `uv` and `pip` show a warning if PyPI has a mark on the version. This mark is a
  *yank*. This is the warning of `uv` for a version `1.2.3`:

  ```text
  warning: `evalpin==1.2.3` is yanked (reason: "Broken release. Use 1.2.4.")
  ```

- **The issues.** A [pinned issue](https://github.com/evalpin/evalpin/issues) has the number of the bad version, and
  tells you what to do.
- **The release notes.** The [notes of the bad version](https://github.com/evalpin/evalpin/releases) start with the
  same text.

The warning does not stop the installation, so your job can stay green. `uv` shows it only when it installs the
version, and not when it takes the version from its cache. The [GitHub Action](ci-recipe.md#the-github-action) installs
its own code, and not the package from PyPI. So its log does not have this warning.

## If you use the bad version

Change the version yourself. A yank does not remove a version. PyPI does not give a yanked version to new
installations, but an exact version such as `evalpin==1.2.3` still installs it.

| You use | Change |
|---------|--------|
| `uvx evalpin==1.2.3` or `uv tool install evalpin==1.2.3` in a job | The number, to the new version. |
| The GitHub Action | The commit SHA after `evalpin/evalpin@`, to the commit of the new version. A yank has no effect on the Action. |
| The GitHub Action with the input `version` | The commit SHA and the number in `version`. |
| evalpin on your computer, from `uv` | Run `uv tool install evalpin@latest`. With the terminal app: `uv tool install "evalpin[ui]@latest"`. |
| evalpin on your computer, from `pipx` | Run `pipx install --force evalpin==1.2.4`. |

This command shows the commit SHA of the version `1.2.4`:

```bash
gh api repos/evalpin/evalpin/commits/v1.2.4 --jq .sha
```

The Action is in version 0.2.0 and newer. The issue tells you if you must record again. If there is no new version yet,
use the older version that the issue names.

## Take back a release

This part is for the maintainer. Nobody can replace a published version: its files on PyPI, its tag, and the files of
its GitHub release do not change. So the correction is always a new patch version.

> **If the defect is a security flaw**, steps 2, 3, and 4 are different, and each of them says how. Until the new
> version is on PyPI, no public text tells what the flaw is: no reason of a yank, notice, issue, pull request, or
> commit. The work is in the private fork of the advisory. See the
> [disclosure process](../SECURITY.md#disclosure-process).

If more than one version is bad, do steps 2 and 3 for each of them.

In the commands, `BAD` is the bad version, and `FIX` is the new version. No test runs these commands, because they
change PyPI and GitHub.

```bash
export GH_REPO=evalpin/evalpin BAD=1.2.3 FIX=1.2.4
```

### 1. Stop the release workflow

```bash
gh workflow disable release.yml
gh run list --workflow release.yml --all --json databaseId,status --jq '.[] | select(.status != "completed")'
```

Cancel each run in the list with `gh run cancel <databaseId>`. A run that waits for its approval blocks the next
release.

Then see if PyPI has the bad version. The result is `200` if it does, and `404` if not:

```bash
curl -s -o /dev/null -w '%{http_code}\n' "https://pypi.org/pypi/evalpin/$BAD/json"
```

If the result is `404`, PyPI gives this version to nobody. But a user of the Action can have its commit SHA. So write
only the issue of step 3, and then continue with step 4.

### 2. Yank the version

**Security flaw:** The reason has only the version to use, for example `Do not use this version. Use 1.2.2.`

1. Open the [releases of the project](https://pypi.org/manage/project/evalpin/releases/) on PyPI.
2. Click **Options** next to the bad version. Then click **Yank**.
3. Write a reason that has the new version, for example `Broken release. Use 1.2.4.` The installers show this text.
   If the new version is not there yet, name the older good version.

Make sure that the result is `true` for each file:

```bash
curl -s "https://pypi.org/pypi/evalpin/$BAD/json" | jq '.urls[].yanked'
```

### 3. Tell the users

Write the [notice](#the-notice) to the file `notice.md`, outside of the repository.

**Security flaw:** The notice has only the bad version and the version to use. It does not tell what goes wrong, or who
has the problem.

Put the notice before the old release notes, because `gh release edit` replaces the full text. If the first command
says `release not found`, GitHub has no release for this version. This occurs if the workflow stopped after the job
`publish`. Then write only the issue.

```bash
gh release view "v$BAD" --json body --jq .body > old.md
cat notice.md old.md > new.md
gh release edit "v$BAD" --notes-file new.md
```

Then open an issue with the notice, and pin it. If the new version is not there yet, the title has the older good
version:

```bash
gh issue create --title "Version $BAD is bad: use $FIX" --body-file notice.md
gh issue pin <number>
```

### 4. Publish the new version

**Security flaw:** Do not open a usual pull request for the correction. Make the correction and its test in the private
fork of the advisory. CI does not run there, so run all tests on your computer before the merge. The merge makes the
correction and the test public. So prepare the change of item 2 on your computer before the merge, and then do all
items without a pause. Publish the advisory when the new version is on PyPI.

1. Merge a pull request with the correction. It has a test that fails without the correction.
2. Merge a second pull request with the new version. Change the version in `pyproject.toml`, `uv.lock`, the README,
   the [CI recipe](ci-recipe.md), and `examples/quickstart`. The tests fail if one of them has the old version. Also
   add a section to `CHANGELOG.md`.
3. Enable the workflow with `gh workflow enable release.yml`.
4. Push the tag of the new version, for the merge commit of the second pull request.
5. Approve the job `publish`, after the jobs `prepare`, `build`, and `attest` are green.
6. Make sure that the jobs `verify` and `github-release` are green. `verify` installs the new version from PyPI.
7. [Verify the release](../SECURITY.md#verify-a-release) from your computer.

### 5. Complete the notice

Add the new version and its commit SHA to the notice. For a security flaw, add the link to the published advisory.
Change the issue, and the release notes if GitHub has them. For the release notes, use the file `old.md` of step 3
again. Then write the cause in the issue, and close it.

### The notice

```text
Version 1.2.3 of evalpin has a defect: <what goes wrong, and when>.
Who has the problem: <for example, each user of max_drop>.
What to do: use version 1.2.4. In a job, change evalpin==1.2.3 to evalpin==1.2.4.
If you use the GitHub Action, change its commit SHA to <SHA of v1.2.4>.
Recordings: <no change is necessary, or: run evalpin record again>.
```

Before the new version is on PyPI, the third and the fourth line are different. Write there that a new version comes.
Also write which older version does not have the defect.
