#!/usr/bin/env bash
# Release gate for the "prepare" job of release.yml (plan 05, sections 7.1 step 3 and 15.2).
#
#   scripts/check_release.sh TAG SHA
#
# TAG is github.ref_name (for example v0.1.0). SHA is github.sha, the tagged commit.
# Run it from the repository root after a checkout with fetch-depth 0. It never fetches.
# It checks all of these and reports every failed check, not only the first:
#   a. TAG is exactly vX.Y.Z (no pre-release or build suffix).
#   b. SHA is an ancestor of the main ref (RELEASE_MAIN_REF, default origin/main).
#   c. SHA is the commit that HEAD points to.
#   d. project.version in pyproject.toml equals X.Y.Z.
#   e. CHANGELOG.md has a "## [X.Y.Z]" or "## X.Y.Z" section with a body.
#      The body is written to notes.md in the current directory.
#   f. README.md and the pages in docs/ have no sentence such as "No release has the app yet". Each release makes
#      it false. The decision records in docs/adr/ are not checked, because they describe the day of the decision.
# Exit codes: 0 all checks passed, 1 a check failed, 2 wrong usage.
# A wrong version on PyPI cannot be undone, so this script is the only gate before upload.
set -euo pipefail

[[ $# -eq 2 ]] || { echo "usage: $0 TAG SHA" >&2; exit 2; }
tag=$1
sha=$2
main_ref=${RELEASE_MAIN_REF:-origin/main}

failed=0
fail() {
  echo "check_release: FAIL: $1" >&2
  failed=1
}
pass() { echo "check_release: ok: $1"; }

notes_tmp=$(mktemp)
trap 'rm -f "$notes_tmp"' EXIT

# a. Tag format.
version=""
num='(0|[1-9][0-9]*)'
if [[ "$tag" =~ ^v${num}\.${num}\.${num}$ ]]; then
  version=${tag#v}
  pass "tag $tag matches vX.Y.Z"
else
  fail "tag \"$tag\" is not vX.Y.Z (digits only, no leading zeros, no suffix). Fix: push a tag such as v0.1.0."
fi

# b. Tagged commit is on main.
full_sha=""
if ! full_sha=$(git rev-parse --verify --quiet "${sha}^{commit}"); then
  full_sha=""
  fail "commit \"$sha\" does not exist in this checkout."
fi
if ! git rev-parse --verify --quiet "${main_ref}^{commit}" >/dev/null; then
  fail "main ref \"$main_ref\" does not exist. Fix: check out with fetch-depth: 0 so that origin/main exists."
elif [[ -n "$full_sha" ]]; then
  if git merge-base --is-ancestor "$full_sha" "$main_ref"; then
    pass "commit $full_sha is on $main_ref"
  else
    fail "commit $full_sha is not on $main_ref. Fix: merge the release pull request first and tag the merge commit."
  fi
fi

# c. Checkout is the tagged commit.
head_sha=$(git rev-parse --verify --quiet "HEAD^{commit}" || true)
if [[ -n "$full_sha" && "$head_sha" == "$full_sha" ]]; then
  pass "HEAD is the tagged commit"
else
  fail "HEAD (${head_sha:-none}) is not the tagged commit (${full_sha:-$sha}). Fix: check out the tagged commit."
fi

if [[ -z "$version" ]]; then
  echo "check_release: skipped: checks d and e need a valid tag." >&2
else
  # d. Version in pyproject.toml.
  if py_version=$(python3 -c '
import sys, tomllib
with open("pyproject.toml", "rb") as f:
    print(tomllib.load(f)["project"]["version"])
' 2>/dev/null); then
    if [[ "$py_version" == "$version" ]]; then
      pass "pyproject.toml version is $version"
    else
      fail "pyproject.toml project.version is \"$py_version\" but the tag is \"$version\". Fix: change the version in the release pull request."
    fi
  else
    fail "cannot read project.version from pyproject.toml. Fix: add a static version to the [project] table."
  fi

  # e. Changelog section.
  if [[ ! -f CHANGELOG.md ]]; then
    fail "CHANGELOG.md does not exist. Fix: add it with a section \"## [$version]\"."
  else
    awk -v ver="$version" '
      function is_heading(line,   rest) {
        if (substr(line, 1, 3) != "## ") return 0
        rest = substr(line, 4)
        sub(/^[ \t]+/, "", rest)
        if (substr(rest, 1, length(ver) + 2) == "[" ver "]") {
          c = substr(rest, length(ver) + 3, 1)
          return (c == "" || c == " " || c == "\t")
        }
        if (substr(rest, 1, length(ver)) == ver) {
          c = substr(rest, length(ver) + 1, 1)
          return (c == "" || c == " " || c == "\t")
        }
        return 0
      }
      { sub(/\r$/, "") }
      state == 2 { exit }
      state == 0 && is_heading($0) { state = 1; next }
      state == 1 && substr($0, 1, 3) == "## " { state = 2; exit }
      state == 1 { lines[++n] = $0 }
      END {
        s = 1; e = n
        while (s <= e && lines[s] ~ /^[ \t]*$/) s++
        while (e >= s && lines[e] ~ /^[ \t]*$/) e--
        for (i = s; i <= e; i++) print lines[i]
        exit (state == 0 ? 3 : 0)
      }' CHANGELOG.md >"$notes_tmp" && section_rc=0 || section_rc=$?
    if [[ $section_rc -eq 3 ]]; then
      fail "CHANGELOG.md has no section \"## [$version]\". Fix: add the section to the release pull request."
    elif [[ $section_rc -ne 0 ]]; then
      fail "cannot read the CHANGELOG.md section for $version."
    elif [[ ! -s "$notes_tmp" ]]; then
      fail "the CHANGELOG.md section for $version is empty. Fix: write the release notes under the heading."
    else
      pass "CHANGELOG.md has a section for $version"
    fi
  fi
fi

# f. No page says that something is not in a release yet.
if old_pages=$(python3 -c '
import re
from pathlib import Path
pages = [Path("README.md"), *sorted(Path("docs").rglob("*.md"))]
for page in pages:
    if page.is_file() and page.parts[:2] != ("docs", "adr"):
        # One line, with no Markdown mark for bold text or a quote.
        text = re.sub(r"[\s*_>]+", " ", page.read_text(encoding="utf-8"))
        for found in re.findall(r"\bno release\b[^.!?]{0,100}?\byet\b", text, re.IGNORECASE):
            print(f"{page}: \"{found}\"")
'); then
  if [[ -z "$old_pages" ]]; then
    pass "no page says that something is not in a release yet"
  else
    while IFS= read -r line; do
      fail "$line is false after this release. Fix: change the sentence in the release pull request."
    done <<<"$old_pages"
  fi
else
  fail "cannot read README.md and the pages in docs/."
fi

if [[ $failed -ne 0 ]]; then
  rm -f notes.md
  echo "check_release: the release checks failed. Nothing was released." >&2
  exit 1
fi

cp "$notes_tmp" notes.md
pass "wrote notes.md"
