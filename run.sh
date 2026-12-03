#!/usr/bin/env sh
# Ledgerly — start on macOS / Linux. First run creates the virtual environment.
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi
[ -f data/samples/01_sharma_SOS-2026-1142.pdf ] || .venv/bin/python scripts/generate_samples.py
echo "Ledgerly on http://localhost:8000"
exec .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
