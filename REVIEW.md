# Review instructions

The worst failure in this repository is a false pass: `evalpin check` exits with 0, but a score is too low, a
recording is stale, or the comparison did not occur. These failures are also always Important:

- An API key gets into a file, the output, or a request to another host.
- `evalpin record` can cost more than the spend cap.
- evalpin reads or writes a file outside the project because of a file in a pull request.
- The request key changes for a request that did not change.

## Evidence

- Give the file and the line for each claim about behavior, and an input that shows the failure.
- If a defect is part of a pattern, name the other places too.
- In a second review of the same pull request, read only the new commits.

## Defects that came back in earlier reviews

| Look for | Examples |
|----------|----------|
| An error, an early return, or an empty list that leaves exit code 0 | #115, #129 |
| A file that gives an exception with no handler (exit 70). Python raises `ValueError` for a number with more than 4300 digits, `RecursionError` for deep nesting, and `OSError` for a long name or for a file in place of a folder. | #113, #116, #124, #127 |
| A path that leaves the project through `..`, an absolute path, or a symbolic link. Look also at the case that a folder on the path does not exist. | #116, #127, #160 |
| A `git` call that a tag, a branch name, a path with `:`, or the git configuration of the user can change | #117, #147 |
| Text that is escaped or cut before the key is removed, and output that does not go through the redactor | #122 |
| A paid call before all free checks are complete, and a cost that is not known but does not count as the worst case | #125 |
| Text of a prompt that is different in each run, so that the request key changes | #116, #127 |
| `Closes #n` in the pull request, but the change does not meet all criteria of the issue | #122, #123 |

A new rule needs a test that fails without the change.

## Skip

- Format, lint, types, sign-off, and the audit of the workflow files. CI does these checks.
- `uv.lock`, but report a new package, or a package that does not come from pypi.org.
- Style and names are a Nit. Report a maximum of five.
