#!/usr/bin/env bash
# Dependency audit with pip-audit (D-060). Dependabot alerts do not read uv.lock,
# so this script is the required dependency check.
#
#   scripts/pip_audit.sh full           Audit every package in uv.lock (all groups).
#   scripts/pip_audit.sh diff BASE_SHA  Audit only the packages that are new or changed
#                                       since BASE_SHA. An advisory on an unchanged package
#                                       does not fail an unrelated pull request (A05-12).
set -euo pipefail

PIP_AUDIT_SPEC="pip-audit==2.10.1"

work=$(mktemp -d)
cleanup() {
  git worktree remove --force "$work/base" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

# Write the pinned "name==version" lines of the uv.lock in directory $1 to file $2.
export_lock() {
  (cd "$1" && uv export --locked --all-groups --no-emit-project --no-hashes \
    --format requirements-txt --quiet) |
    grep -E '^[A-Za-z0-9._-]+==' | sed -E 's/[[:space:]]*;.*$//' | sort -u >"$2"
}

audit() {
  uvx --quiet --from "$PIP_AUDIT_SPEC" pip-audit --requirement "$1" --no-deps --disable-pip \
    --progress-spinner off --desc on
}

case "${1:-}" in
  full)
    export_lock . "$work/head.txt"
    echo "pip-audit: full audit of $(wc -l <"$work/head.txt") packages in uv.lock."
    audit "$work/head.txt"
    ;;
  diff)
    [[ $# -eq 2 ]] || { echo "usage: $0 diff BASE_SHA" >&2; exit 2; }
    export_lock . "$work/head.txt"
    git worktree add --quiet --detach "$work/base" "$2"
    if [[ -f "$work/base/uv.lock" ]]; then
      export_lock "$work/base" "$work/base.txt"
    else
      : >"$work/base.txt"
    fi
    comm -13 "$work/base.txt" "$work/head.txt" >"$work/changed.txt"
    if [[ ! -s "$work/changed.txt" ]]; then
      echo "pip-audit: no new or changed packages since ${2:0:12}."
      exit 0
    fi
    echo "pip-audit: $(wc -l <"$work/changed.txt") new or changed packages since ${2:0:12}:"
    sed 's/^/  /' "$work/changed.txt"
    audit "$work/changed.txt"
    ;;
  *)
    echo "usage: $0 full | diff BASE_SHA" >&2
    exit 2
    ;;
esac
