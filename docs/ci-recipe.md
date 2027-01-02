# CI recipe

This page gives a GitHub Actions job for `evalpin check`, the steps for a pull request from a fork, and
a workflow that makes new recordings. [How evalpin works](how-it-works.md) explains what a green check
proves. The [reference](reference.md) has the exact rules.

A test runs the commands of these workflows and examines the workflows with
[zizmor](https://docs.zizmor.sh). We did not run all of them on GitHub. See
[What we did not test](#what-we-did-not-test).

- [The check job](#the-check-job)
- [Problems that can hide a failure](#problems-that-can-hide-a-failure)
- [Pull requests from forks](#pull-requests-from-forks)
- [Live refresh by the maintainer](#live-refresh-by-the-maintainer)
- [What we did not test](#what-we-did-not-test)

## The check job

Copy this text to `.github/workflows/evalpin.yml`. The job has three steps and needs no secret.

<!-- workflow: check -->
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
          fetch-depth: 0
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
        with:
          version: "0.13.15"
          working-directory: ${{ runner.temp }}
          enable-cache: false
      - run: uvx evalpin==0.2.0 check
```

- `fetch-depth: 0` gets the base branch. `max_drop` and the list of changed recordings need it.
- The job installs one version of evalpin from PyPI. To use a newer release, change the number.
- Each action has a commit SHA, because a person can move a tag to different code.
- If `evalpin.yaml` is in a subfolder, add `--config <folder>/evalpin.yaml`.

Then make the job `check` a required status check in the branch rules of your repository. Without this
rule, a person can merge a pull request with a red check. Do not add a `paths` filter to the workflow. If
GitHub skips the workflow, a required check stays in the state "Pending".

### The GitHub Action

The repository of evalpin is also a GitHub Action. It does the steps of the job above after the checkout: it
installs `uv` and evalpin, gets the base branch, and runs `evalpin check`. Version 0.2.0 is the first
release that contains it.

```yaml
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - uses: evalpin/evalpin@COMMIT_SHA
        with:
          config: evalpin.yaml
```

- Replace `COMMIT_SHA` with the full commit SHA of a release. The Action then installs the code of this commit.
- In a release after 0.2.0, the Action also installs the dependencies from the `uv.lock` of its commit. These are the
  versions that our CI tests. If the hash of a package is wrong, the installation fails, and `check` does not run.
  The Action of 0.2.0 installs the newest permitted version of each dependency.
- With `uv.lock`, the Action gets the packages from `files.pythonhosted.org`, and only as wheels. If your runner can
  use only the package index of your company, set `version`. Also set it if a package has no wheel for your system.
- `config` is the path of the config file. The default is `evalpin.yaml`.
- `version` installs an exact version from PyPI in place of the code of the Action, for example
  `version: 0.2.0`. Then the Action does not use `uv.lock`, and it does not check the hashes. So use
  `version` only if you need it.
- `base-ref` is for an event with no base branch. In a merge queue, set it to
  `${{ github.event.merge_group.base_sha }}` and add `fetch-depth: 0` to the checkout. In a pull request, this value
  is empty, and the Action uses the base branch. With no base, `check` does not apply `max_drop`.
- The Action runs only `check`. It needs no secret, and it fails with the exit code of `check`.
- The checkout needs no `fetch-depth: 0`, because the Action gets the base branch. In a private repository, do
  not set `persist-credentials: false`: the Action uses these credentials to get the base branch. Code that
  runs later in the same job can read them, so give the job only `contents: read`.
- Do not set `path` in the checkout step. The Action looks for the repository in the default folder.
- The Action installs `uv`. The later steps of the same job then use this `uv`, and its folder for Python.

### The job summary and the report file

On GitHub Actions, `check` adds its report to the job summary. No flag is necessary. The report has the
score of each metric, the wrong and the changed replies, the stale and missing recordings, and the changed
recordings.

To keep the report as a file, replace the last step with these two steps:

<!-- steps: report -->
```yaml
      - run: uvx evalpin==0.2.0 check --report-md evalpin-report.md
      - if: ${{ !cancelled() }}
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: evalpin-report
          path: evalpin-report.md
```

The condition `!cancelled()` is necessary, because the report is most useful when `check` fails. In a
public repository, other persons can read the job summary and the report file. The report shows the first 60
characters of wrong and changed replies. For a stale recording, it shows parts of the prompt.

### The base branch is not in the clone

Without `fetch-depth: 0`, the clone has only one commit. If `check` cannot find the base branch, it
exits with 2. It does not continue without `max_drop`:

<!-- output: missing base -->
```text
error: base ref `origin/main` not found. Use `actions/checkout` with `fetch-depth: 0`, or run: git fetch --no-tags --depth=1 origin +refs/heads/main:refs/remotes/origin/main
```

Add `fetch-depth: 0` to the checkout step. In a very large repository, you can run the `git fetch`
command of the message in a step before `check`.

### Merge queue

GitHub sets `GITHUB_BASE_REF` only for the events of a pull request. In a merge queue, the variable is
empty. Then `check` does not apply `max_drop`, and it prints the notice `no base ref`. So give the base commit
yourself. Make two changes in the workflow:

1. Replace the line `on: pull_request` with this text:

   <!-- steps: queue trigger -->
   ```yaml
   on:
     pull_request:
     merge_group:
   ```

2. Replace the last step with this step:

   <!-- steps: queue -->
   ```yaml
         - env:
             QUEUE_BASE: ${{ github.event.merge_group.base_sha }}
           run: uvx evalpin==0.2.0 check ${QUEUE_BASE:+--base-ref "$QUEUE_BASE"}
   ```

In a pull request, `QUEUE_BASE` is empty, and `check` uses `GITHUB_BASE_REF`. The same rule applies to
each other event with no base branch, such as `push` or `workflow_dispatch`: use `--base-ref`.

For a branch, write `--base-ref origin/main`, not `--base-ref main`. The clone of a CI job can have no local
branch `main`. Then `check` exits with 2, or it uses a tag with the name `main`. On a `push` to `main`,
`origin/main` is the new commit itself. Give `check` the commit before the push, which GitHub has in
`github.event.before`. Use `env` for it, as in the step above.

## Problems that can hide a failure

In these conditions, GitHub can show a green check when you expect a failure.

| Condition | Result | What to do |
|-----------|--------|------------|
| A pipe, such as `evalpin check \| tee log.txt` | The default shell of a `run` step gives the exit code of `tee`. The job is green. | Use `--report-md`. If you must use a pipe, add `shell: bash` to the step. This sets `pipefail`. |
| `python -m evalpin check` | Python can load a file of the pull request, such as `pydantic.py`, in place of the installed package. | Use the command `evalpin` or `uvx`. |
| The pull request renames the folder of `evalpin.yaml` | The base branch has no score file at the new path. `check` does not apply `max_drop` and prints a warning. | Rename the folder in a separate pull request that changes no prompt, case, or recording. |
| `.evalpin/` is a git submodule | The base branch never has a score file at this path. Each run has the same warning, and `max_drop` never applies. | Commit `.evalpin/` in the repository of `evalpin.yaml`. |
| The cases are in a git submodule | The default checkout gets no submodules, and `check` exits with 2. If you set `submodules: true`, a different commit of the submodule gives no line `cases file changed`. | Keep the cases in the repository of `evalpin.yaml`. If you cannot, read the diff of the submodule. |
| The full project is in a git submodule | `origin/main` is the branch of the submodule, not of the parent repository. There is no warning. | Run `check` in the pull requests of the submodule repository. |

Read the lines that start with `warning:` and `notice:` in the report, also when the job is green. They
name each comparison that did not occur.

## Pull requests from forks

The check job runs on a pull request from a fork with no change. It needs no secret, and GitHub gives
none to a fork. Do not change the trigger to `pull_request_target`: that event can give your secrets to
the code of the fork.

### Steps for the contributor

You do not need an API key.

1. Change the prompt, the cases, or the config. Do not edit a recording by hand.
2. Open the pull request. The check fails with exit 3 if a recording is stale or missing. This is correct.
3. Ask the maintainer to make the recordings.

### Steps for the maintainer

These steps also apply if the pull request changes only recordings. Do them on your computer.

CAUTION: `evalpin record` uses your API key and your money with the config of the contributor. Read
[the rules for forks](how-it-works.md#pull-requests-from-forks) first.

1. Read the full diff on GitHub, as [the trust model](how-it-works.md#what-a-reviewer-must-read) tells
   you. Continue only if you accept the config, the prompts, and the cases.
2. Install evalpin. Do this before you get the pull request:

   ```bash
   uv tool install evalpin==0.2.0
   ```

3. Get the pull request. In this example, it has the number 123 and the base branch `main`:

   ```bash
   gh pr checkout 123
   git fetch origin main
   ```

4. Go to the folder that contains `evalpin.yaml`. Remove all changes of the contributor in `.evalpin/`:

   <!-- commands: fork reset -->
   ```bash
   git restore --source="$(git merge-base origin/main HEAD)" --staged --worktree -- .evalpin
   ```

   This is necessary, because `record` keeps a recording with a correct key, also if its reply is false.
   If the base branch has no `.evalpin/`, run `git rm -r .evalpin` instead.

5. Make the recordings. Use your own spend cap:

   <!-- commands: fork record -->
   ```bash
   evalpin record --max-cost 1.00
   evalpin check --base-ref origin/main
   git add .evalpin
   git diff --cached
   ```

   Use only the installed command `evalpin`. Do not use `uv run evalpin` or `python -m evalpin`. They can
   run the code of the contributor, and that code can read your key.

   For more safety, run `evalpin record` in a container or a virtual machine that holds only the API key of the
   provider. Run the commands that need your GitHub login outside of it.

6. Read each new reply in the diff, and each new grade of a judge. Then commit the files and push them:

   ```bash
   git commit -m "Update the recordings"
   git push
   ```

   The push is possible only if the contributor permits edits by maintainers. If it fails, push the
   commit to a new branch of your repository, and open a pull request from there.

## Live refresh by the maintainer

`evalpin record` on your computer is sufficient for most projects. Then your repository needs no secret.

This workflow is for a different purpose: it makes new recordings of one suite on `main`, where the
recordings are fresh. Use it to see if the model gives different replies now. It costs money. `record`
does not call the model for a fresh recording, so the workflow deletes the recordings of the suite first.

### Prepare the repository

1. In the settings of the repository, make an environment with the name `live-record`.
2. In this environment, permit deployments only from the branch `main`, and add yourself as a required
   reviewer. GitHub does not have all these rules in each plan.
3. Add the API key as a secret of this environment, not of the repository. The workflow below uses the
   name `OPENAI_API_KEY`. The name must be the value of `api_key_env` in `evalpin.yaml`. If the suite has a
   [judge](reference.md#llm-rubric) with a different provider, add the key of that provider in the same way. Add
   it also to `env` of the step `Record the suite again`.
4. Use a key that is only for this workflow. Set a spend limit for it in the account of your provider.

The rule for `main` is important. Without it, each person who can push a branch can change the workflow
and read the key.

### The workflow

Copy this text to `.github/workflows/live-refresh.yml`. It works only if `evalpin.yaml` is in the top folder
of the repository:

<!-- workflow: live refresh -->
```yaml
name: live-refresh
on:
  workflow_dispatch:
    inputs:
      suite:
        description: Name of the suite
        required: true
      max-cost:
        description: Spend cap in USD
        required: true
        default: "1.00"
permissions: {}
jobs:
  record:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    environment: live-record
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
        with:
          version: "0.13.15"
          working-directory: ${{ runner.temp }}
          enable-cache: false
      - name: Install evalpin, with no secret in this step
        run: uv tool install evalpin==0.2.0
      - name: Record the suite again
        env:
          SUITE: ${{ inputs.suite }}
          MAX_COST: ${{ inputs.max-cost }}
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
        run: |
          rm -rf ".evalpin/recordings/$SUITE"
          evalpin record --suite "$SUITE" --max-cost "$MAX_COST"
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: evalpin-state
          path: .evalpin/
          include-hidden-files: true
          if-no-files-found: error
          retention-days: 3
  push:
    needs: record
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      contents: write # to push the new branch
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - run: rm -r .evalpin
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          name: evalpin-state
          path: .evalpin/
      - name: Push the recordings to a new branch
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          git add .evalpin
          if git diff --cached --quiet; then
            echo "The recordings did not change."
            exit 0
          fi
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git commit -m "Refresh the recordings"
          gh auth setup-git
          git push origin "HEAD:refs/heads/refresh/$GITHUB_RUN_ID"
```

- The only trigger is `workflow_dispatch`. Only a person with write access can start it, and it runs on a
  branch of your repository. So it never runs on the code of a fork.
- Do not add a different trigger. Do not push the branch of a fork to your repository for this workflow.
- The job `record` has the key, but it cannot write to the repository. The job `push` can write, but it
  does not have the key. It commits only `.evalpin/`.
- `include-hidden-files` is necessary, because the name `.evalpin` starts with a period.
- `--max-cost` is the spend cap. It replaces `max_cost_usd` of the config. If the worst-case cost is above
  the cap, `record` makes no call and exits with 4.
- If your provider has a different host, add `EVALPIN_ALLOWED_HOSTS` to the `env` of the record step.
- If `record` stops with an error, the workflow makes no branch. The replies of that run are lost, but the
  provider can bill them.

### Run it

1. Start the workflow on `main`: open the **Actions** tab, or use the GitHub CLI:

   ```bash
   gh workflow run live-refresh.yml -f suite=qa -f max-cost=1.00
   ```

2. Approve the deployment to `live-record`.
3. Open a pull request from the new branch `refresh/<run-id>` yourself. GitHub does not start the check job
   for a pull request that a workflow opens with its own token.
4. Read each changed reply before you merge.

## What we did not test

- We tested the commands of each workflow with the `fake` provider on Linux, and the workflows with
  zizmor. CI runs `evalpin check` with the job summary on GitHub for each pull request of this repository.
- We did not run these parts on GitHub: the installation with `uvx`, a merge queue, the live refresh
  workflow, its environment, and the two artifact actions.
- We tested `record` with one real provider: the Claude API through its OpenAI-compatible endpoint.
  We did not test it with the API of OpenAI.
- The statements about events, secrets, tokens, and branch rules are from the documentation of GitHub.
- The installation with `uvx` or `uv tool install` does not lock the dependencies of evalpin. A bad version of a
  dependency can read the key in the record step.
