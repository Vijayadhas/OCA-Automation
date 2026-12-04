#!/usr/bin/env bash
# UCID Configurator POC - start on macOS or Linux:  ./run.sh
set -euo pipefail
cd "$(dirname "$0")"

PY="$(command -v python3 || command -v python || true)"
if [ -z "$PY" ]; then
  echo "[ERROR] Python 3.10 or newer is needed: https://www.python.org/downloads/" >&2
  exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "Creating the Python environment (first start only)..."
  "$PY" -m venv .venv
fi
if ! .venv/bin/python -c "import openpyxl" 2>/dev/null; then
  echo "Installing openpyxl (first start only)..."
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
fi
[ -f .env ] || cp .env.example .env
exec .venv/bin/python -m app
