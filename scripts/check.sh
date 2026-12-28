#!/usr/bin/env bash
# The checks that need no build, for CI, for a release and before a push. Each one
# runs, so one push can correct everything they find. zizmor also asks GitHub whether
# each pinned commit is its tag's when GH_TOKEN is set.
set -uo pipefail
cd "$(dirname "$0")/.." || exit
[[ -d .venv/bin ]] && PATH="$PWD/.venv/bin:$PATH"

failed=()
check() {
  echo "== $*"
  "$@" || failed+=("$*")
}

check python scripts/check_pins.py
check python scripts/check_repo.py
check actionlint
check actionlint examples/*.yml
check zizmor --quiet .
check shellcheck scripts/check.sh
check ruff check
check ruff format --check
check codespell
check python scripts/lock.py verify --offline
check pytest -q

if ((${#failed[@]})); then
  echo
  printf 'Failed: %s\n' "${failed[@]}"
  exit 1
fi
