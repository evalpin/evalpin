#!/usr/bin/env bash
# Developer Certificate of Origin check (D-031).
#
#   scripts/check_dco.sh BASE_SHA HEAD_SHA   CI mode: check every non-merge commit in BASE..HEAD.
#   scripts/check_dco.sh --msg-file FILE     commit-msg hook mode: check one message.
#
# Each commit needs the trailer "Signed-off-by: <author name> <author email>".
# CI exempts only the bots dependabot[bot] and github-actions[bot], and only by the
# pull-request author login and type. A commit email suffix is never an exemption,
# because any author can set it.
set -euo pipefail

fix_help() {
  cat >&2 <<'MSG'

How to fix:
  New commit:          git commit -s
  Last commit:         git commit --amend -s
  All commits of a PR: git rebase --signoff <base-branch>
Then push again (git push --force-with-lease for a changed commit).
The sign-off certifies the Developer Certificate of Origin: https://developercertificate.org
MSG
}

if [[ "${1:-}" == "--msg-file" ]]; then
  [[ $# -eq 2 ]] || { echo "usage: $0 --msg-file FILE" >&2; exit 2; }
  ident=$(git var GIT_AUTHOR_IDENT)
  expected="Signed-off-by: ${ident% * *}"
  if git interpret-trailers --parse <"$2" | grep -Fxq -- "$expected"; then
    exit 0
  fi
  echo "dco: the commit message has no line \"${expected}\"." >&2
  fix_help
  exit 1
fi

[[ $# -eq 2 ]] || { echo "usage: $0 BASE_SHA HEAD_SHA | --msg-file FILE" >&2; exit 2; }
base=$1
head=$2

if [[ "${PR_AUTHOR_TYPE:-}" == "Bot" ]] &&
   [[ "${PR_AUTHOR:-}" == "dependabot[bot]" || "${PR_AUTHOR:-}" == "github-actions[bot]" ]]; then
  echo "dco: skipped for the bot author ${PR_AUTHOR}."
  exit 0
fi

fail=0
count=0
while IFS=$'\t' read -r sha name email; do
  count=$((count + 1))
  expected="Signed-off-by: ${name} <${email}>"
  if ! git log -1 --format=%B "$sha" | git interpret-trailers --parse | grep -Fxq -- "$expected"; then
    echo "dco: commit ${sha:0:12} has no line \"${expected}\"." >&2
    fail=1
  fi
done < <(git log --no-merges --format='%H%x09%an%x09%ae' "${base}..${head}")

if ((fail)); then
  fix_help
  exit 1
fi
echo "dco: ${count} commit(s) signed off."
