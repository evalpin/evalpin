# Governance

This page tells you who decides in evalpin, how a decision occurs, and what occurs if the maintainer stops.

## Roles

| Role | Who | Can do |
|------|-----|--------|
| Maintainer | [@AbhiramVSA](https://github.com/AbhiramVSA) | Merge, release, change the settings, and apply the [Code of Conduct](CODE_OF_CONDUCT.md) |
| Contributor | Each person who opens an issue, a discussion, or a pull request | Propose a change, and comment on the changes of other people |

evalpin has one maintainer, and the maintainer has the final decision. The project is not part of a
foundation.

## Decisions

| Change | How we decide |
|--------|---------------|
| A small change, for example a bug fix or a correction of the docs | A pull request |
| A new option, or a different behavior that a user can see | An issue first, then a pull request |
| A file format, an exit code, or the request key | An issue first. The [changelog](CHANGELOG.md) shows a breaking change. |
| The architecture | A pull request with a record in [docs/adr](docs/adr/index.md) |

If people do not agree, the maintainer decides and writes the reason in the issue or in the pull request.

Security reports are private until there is a fix. [SECURITY.md](SECURITY.md) has the procedure.

## Merges and releases

- `main` is the only permanent branch. Each change gets there through a pull request, and this includes the
  changes of the maintainer. The required checks must pass.
- GitHub does not let a person approve their own pull request. So the rules of `main` do not require an
  approval, and a change of the maintainer can merge with no review by a second person.
- A release starts from a tag `v*`. Only the maintainer can push this tag and approve the upload to PyPI.
  [ADR-0012](docs/adr/ADR-0012-release-and-supply-chain.md) describes the release.

There is no fixed date for a release.

## More maintainers

A second maintainer is welcome. There is no fixed number of pull requests that gives you this role. The
maintainer looks for good changes over some months, helpful reviews, and good conduct. You can ask in an issue,
or the maintainer can ask you. A maintainer must use two-factor authentication on GitHub and on PyPI.

## If the maintainer stops

One maintainer is a risk for you. If the maintainer is not available, nobody can merge a change or release a
correction. These facts make the risk smaller:

- The [Apache-2.0 license](LICENSE) lets you make a fork and release it with a different name.
- Your recordings and score files are JSON files in your repository. evalpin has no server, and `evalpin check`
  makes no network call. So your installed version continues to work.
- The release workflow is in this repository, and it uses no stored password.

If the maintainer plans to stop, the README will say so. Then the maintainer will give the project to a new
maintainer or archive the repository.

## Changes to this page

Open a pull request. The maintainer decides.
