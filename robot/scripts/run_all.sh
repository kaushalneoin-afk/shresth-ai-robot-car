#!/usr/bin/env bash
# Run the test suite + ruff from anywhere. Uses ~/piebot-venv if present.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PIE_VENV_PY:-}"
if [ -z "$PY" ]; then
  if [ -x "$HOME/piebot-venv/bin/python" ]; then PY="$HOME/piebot-venv/bin/python"
  else PY="python3"; fi
fi

echo "== ruff =="
"$PY" -m ruff check "$ROOT/app" "$ROOT/tests" "$ROOT/scripts"
echo "== pytest =="
(cd "$ROOT" && "$PY" -m pytest tests -q)