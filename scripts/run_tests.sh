#!/usr/bin/env bash
# Runs every test, several files at the same time. The Resolve tests share one Resolve, so they stay in one process.
# Usage: scripts/run_tests.sh, from any folder of the repo
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
export python="${PYTHON:-.venv/Scripts/python.exe}"

run_part() {
  local output status=0
  output=$("$python" -m pytest -q -p no:cacheprovider "$@" 2>&1) || status=$?
  [ "$status" -eq 5 ] && status=0  # a file without tests
  if [ "$status" -eq 0 ]; then
    printf '%s: %s\n' "$1" "$(tail -n 1 <<< "$output")"
  else
    printf '%s\n' "$output"
  fi
  return "$status"
}
export -f run_part

status=0
if [ -d tests/unit ]; then
  # Reverse order happens to start the slow files first, which shortens the whole run.
  find tests/unit -name 'test_*.py' -print0 | sort -zr | xargs -0 -r -P 6 -n 1 bash -c 'run_part "$1"' _ || status=1
fi
rest=()
while IFS= read -r -d '' file; do rest+=("$file"); done < <(find tests -name 'test_*.py' -not -path 'tests/unit/*' -print0)
[ "${#rest[@]}" -eq 0 ] || run_part "${rest[@]}" || status=1
exit "$status"
