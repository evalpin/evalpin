#!/usr/bin/env bash
# Runs the quickstart commands of the README exactly as they are written (EG-054).
#
#   scripts/readme_commands.sh [README]   default: README.md of this repository
#
# evalpin must be on PATH. CI installs it from the commit, and release.yml installs it from PyPI.
#
# Markers in the README. The fence must follow on the next line.
#   <!-- ci:quickstart -->  a ```bash block. Each line is one command. It must exit with 0, or
#                           with N if the line ends with "# exit N".
#   <!-- ci:output -->      a ```text block. It must equal the output (stdout and stderr) of the
#                           last marked bash block. A line "..." stands for any number of lines.
# Blocks with no marker do not run.
#
# The commands run in one shell, in a new folder, with no API key and no CI variable. The folder
# evalpin/ with the example comes from this checkout and takes the place of the `git clone` line.
# Exit codes: 0 all commands agree with the README, 1 a command or a block does not, 2 wrong usage.
set -euo pipefail

if [[ -z ${README_COMMANDS_CLEAN:-} ]]; then
  exec env -i README_COMMANDS_CLEAN=1 PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
    LC_ALL=C.UTF-8 bash "$0" "$@"
fi

root=$(cd "$(dirname "$0")/.." && pwd)
readme=${1:-$root/README.md}
if [[ $# -gt 1 || ! -f $readme ]]; then
  echo "usage: scripts/readme_commands.sh [README]" >&2
  exit 2
fi
command -v evalpin >/dev/null || { echo "error: evalpin is not on PATH. Install it first." >&2; exit 2; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail() {
  echo "error: $*" >&2
  exit 1
}

# One record for each line: B starts a bash block, C is a command, O is a line of expected
# output, and E ends a text block.
awk '
  function stop(why) { printf "error: %s:%d: %s\n", FILENAME, FNR, why > "/dev/stderr"; bad = 1; exit 1 }
  want != "" {
    if ($0 != "```" want) stop("the line after the marker must be ```" want)
    fence = want; want = ""
    if (fence == "bash") print "B"
    next
  }
  fence != "" && $0 == "```" { if (fence == "text") print "E"; fence = ""; next }
  fence == "bash" { print "C" $0; next }
  fence == "text" { print "O" $0; next }
  $0 == "<!-- ci:quickstart -->" { want = "bash"; next }
  $0 == "<!-- ci:output -->" { want = "text"; next }
  /ci:quickstart|ci:output/ { stop("a marker must be alone on its line") }
  END { if (!bad && (want != "" || fence != "")) stop("the marked block does not end") }
' "$readme" >"$tmp/records" || exit 1

# Compares two files line by line. A line "..." in the first file stands for any lines.
same_output() {
  awk '
    NR == FNR { want[++n] = $0; next }
    { got[++m] = $0 }
    END {
      i = j = 1
      while (j <= m) {
        if (i <= n && want[i] == "...") { star = i++; mark = j }
        else if (i <= n && want[i] == got[j]) { i++; j++ }
        else if (star) { i = star + 1; j = ++mark }
        else exit 1
      }
      while (i <= n && want[i] == "...") i++
      exit i <= n
    }' "$1" "$2"
}

mkdir -p "$tmp/work/evalpin/examples"
cp -r "$root/examples/quickstart" "$tmp/work/evalpin/examples/quickstart"
cd "$tmp/work"

commands=0
: >"$tmp/output"
: >"$tmp/expected"
while IFS= read -r record <&3; do
  text=${record:1}
  case ${record:0:1} in
    B) : >"$tmp/output" ;;
    C)
      [[ $text =~ ^[[:space:]]*(#.*)?$ ]] && continue
      [[ $text == *\\ ]] && fail "write one command on one line: $text"
      expected=0
      [[ $text =~ [[:space:]]\#\ exit\ ([0-9]+)$ ]] && expected=${BASH_REMATCH[1]}
      echo "\$ $text"
      # eval keeps the state of the shell, so "cd" has an effect on the next line.
      code=0
      eval "$text" >"$tmp/one" 2>&1 </dev/null || code=$?
      cat "$tmp/one"
      cat "$tmp/one" >>"$tmp/output"
      commands=$((commands + 1))
      [[ $code -eq $expected ]] || fail "exit code $code, but the README says $expected: $text"
      ;;
    O) printf '%s\n' "$text" >>"$tmp/expected" ;;
    E)
      if ! same_output "$tmp/expected" "$tmp/output"; then
        diff -u --label README --label output "$tmp/expected" "$tmp/output" >&2 || true
        fail "the output is not the output in the README"
      fi
      : >"$tmp/expected"
      ;;
  esac
done 3<"$tmp/records"

[[ $commands -gt 0 ]] || fail "$readme has no command with the marker <!-- ci:quickstart -->"
echo "OK: $commands README commands ran, and the exit codes and the output agree."
