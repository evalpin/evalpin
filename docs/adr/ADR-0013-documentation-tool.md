# ADR-0013: Documentation tool: Markdown now, Sphinx later

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

The first version has few functions, so it needs few pages. GitHub shows Markdown files with no build step.

A docs site can come later, when there are more pages. It must be free, CI must build it, and a broken link must
fail the build. The tool must have support for some years.

## Decision

1. For the first version, the docs for users are the README and three Markdown pages in `docs/`: how evalpin
   works, the reference, and the CI recipe.
2. For the later site, use Sphinx with the theme Furo and the Markdown parser MyST. Publish it on GitHub Pages from
   a release tag, so that the site shows only released behavior.
3. Build the site on each pull request with `sphinx-build -W`, so that a warning is an error.
4. Do not use the extension `intersphinx`. It downloads files of other sites, and a failed download then fails
   the build.
5. Examine the versions and the status of Sphinx and Furo again before this work starts.

## Alternatives

| Alternative | Facts | Result |
|-------------|-------|--------|
| Sphinx, Furo, and MyST | Sphinx 9.2.0 is from 2026-10-21. Furo had no release for about 12 months [1, 2]. | Selected for the later site. |
| Markdown files only | No build and no search. | Selected for the first version. |
| Material for MkDocs | Its support ends on 2027-05-05 [3]. | Rejected. That is less than 5 months after this decision. |
| MkDocs | No release since 2024-08-30 [4]. | Rejected. |
| Zensical | The successor of Material for MkDocs. Status Beta [5]. | Rejected for now. We can examine it again before the work starts. |
| Read the Docs | Free for open source, with ads [6]. | The second choice if GitHub Pages is not sufficient. |
| Cloudflare Pages | 500 builds each month for free [7]. | Not necessary. |

## Consequences

Good:

- The first version needs no docs tool and no docs workflow.
- The site can use the Markdown pages again.
- The limits of GitHub Pages are far above the need: 1 GB for a site, and 100 GB of traffic each month [8].

Bad:

- The Markdown pages have no search and no versions. A reader of `main` can see functions that a release does not
  have.
- Furo has little activity. A new Sphinx version can break it. Then we must use a different theme.
- Some Sphinx functions need the syntax of reStructuredText.

## State on 2026-12-20

- The README and the three pages are in the repository. Tests compare the three pages with the code and examine the
  links between them. CI also runs the commands of the README.
- The folder `docs/adr/` has these records. No test examines them.
- Added on 2026-12-26: CI builds the docs site from the same Markdown pages, and a broken link fails the build. The
  publication is planned ([#38](https://github.com/evalpin/evalpin/issues/38)).
- Added on 2026-12-26: we examined the versions again, as decision 5 says. Sphinx 9.2.0 and Furo 2025.12.19 work
  together. Sphinx 9.2.0 needs Python 3.13.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | Sphinx 9.2.0 is from 2026-10-21. BSD-2-Clause license. | <https://pypi.org/pypi/sphinx/json> | 2026-12-13 |
| 2 | The latest version of Furo is 2025.12.19. MIT license. | <https://pypi.org/pypi/furo/json> | 2026-12-13 |
| 3 | Material for MkDocs gets security updates until 2027-05-05. | <https://github.com/squidfunk/mkdocs-material> | 2026-12-13 |
| 4 | MkDocs 1.6.1 is from 2024-08-30. | <https://pypi.org/pypi/mkdocs/json> | 2026-12-13 |
| 5 | Zensical 0.1.6 is from 2026-12-08. Status Beta. | <https://pypi.org/pypi/zensical/json> | 2026-12-13 |
| 6 | Read the Docs is free for open source projects and shows ads. | <https://about.readthedocs.com/pricing/> | 2026-12-13 |
| 7 | The free plan of Cloudflare Pages has 500 builds each month. | <https://developers.cloudflare.com/pages/platform/limits/> | 2026-12-13 |
| 8 | The limits of GitHub Pages. | <https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits> | 2026-12-13 |
