#!/bin/zsh
# Thin CLI wrapper around resign_runner.py (shared by manual runs and LaunchAgent).
set -euo pipefail
SCRIPT_DIR="${0:A:h}"
PYTHON_BIN="/opt/homebrew/bin/python3"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi
exec "$PYTHON_BIN" "$SCRIPT_DIR/resign_runner.py" "$@"
