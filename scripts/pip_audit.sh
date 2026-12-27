#!/usr/bin/env bash
# Dependency audit with pip-audit (D-060). Dependabot alerts do not read uv.lock,
# so this script is the required dependency check.
#
#   scripts/pip_audit.sh full           Audit every package in uv.lock (all groups).
#   scripts/pip_audit.sh diff BASE_SHA  Do the same if uv.lock, pyproject.toml, or this check changed
#                                       since BASE_SHA. If not, an advisory does not fail an
#                                       unrelated pull request (A05-12).
set -euo pipefail

PIP_AUDIT_SPEC="pip-audit==2.10.1"
INPUTS=(uv.lock pyproject.toml scripts/pip_audit.sh .github/workflows/security.yml)

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

audit_all() {
  local code=0 file
  uv export --locked --all-groups --no-emit-project --no-hashes --format requirements-txt --quiet |
    grep -E '^[A-Za-z0-9._-]+==' | sed -E 's/[[:space:]]*;.*$//' | sort -u >"$work/export.txt"

  # Each version in uv.lock must be in the export, or no one audits it.
  awk -F'"' '/^name = "/ { name = $2 } /^version = "/ && name && name != "evalpin" { print name "==" $2 }' \
    uv.lock | sort -u >"$work/lock.txt"
  if ! diff "$work/lock.txt" "$work/export.txt"; then
    echo "error: the export of uv does not have the same packages as uv.lock (<)."
    exit 1
  fi

  # uv.lock can have two versions of a package, for different Python versions. pip-audit refuses a
  # file with both, so the second version goes to a second file.
  awk -F== -v out="$work/part" '{ n = ++seen[$1]; print > (out n) }' "$work/export.txt"
  for file in "$work"/part*; do
    uvx --quiet --from "$PIP_AUDIT_SPEC" pip-audit --requirement "$file" --no-deps --disable-pip \
      --progress-spinner off --desc on || code=$?
  done
  # $(( )) removes the spaces that wc prints on macOS.
  echo "pip-audit: audited $(($(cat "$work"/part* | wc -l))) of $(($(wc -l <"$work/lock.txt"))) packages in uv.lock."
  return "$code"
}

case "${1:-}" in
  full)
    audit_all
    ;;
  diff)
    [[ $# -eq 2 ]] || { echo "usage: $0 diff BASE_SHA" >&2; exit 2; }
    # An error of git, such as a wrong SHA, runs the audit too.
    if git diff --quiet "$2" HEAD -- "${INPUTS[@]}"; then
      echo "pip-audit: no change of the dependencies since ${2:0:12}."
    else
      audit_all
    fi
    ;;
  *)
    echo "usage: $0 full | diff BASE_SHA" >&2
    exit 2
    ;;
esac
