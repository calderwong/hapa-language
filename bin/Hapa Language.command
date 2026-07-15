#!/bin/zsh
set -eu

SCRIPT_DIR="${0:A:h}"
REPO_ROOT="${SCRIPT_DIR:h}"

if command -v hapa-language >/dev/null 2>&1; then
  exec hapa-language launch --open
fi

if [[ -f "$REPO_ROOT/pyproject.toml" ]]; then
  cd "$REPO_ROOT"
  exec python3 -m hapa_language launch --open
fi

print -u2 'Hapa Language is not installed. Install the wheel, then reopen this launcher.'
exit 1
