#!/usr/bin/env bash
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PYTHON=""
for candidate in python3.12 python3.11 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON=$(command -v "$candidate")
    break
  fi
done
if [[ -z "$PYTHON" ]]; then
  echo "Python 3.11 or 3.12 is required." >&2
  exit 1
fi
if ! command -v npm >/dev/null 2>&1; then
  echo "Node.js/npm is required (Node.js 24 LTS recommended)." >&2
  exit 1
fi

if [[ ! -x .venv/bin/python ]]; then
  "$PYTHON" -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
npm --prefix frontend ci

mkdir -p .local/stage7
if [[ ! -f .local/stage7/roles.json ]]; then
  .venv/bin/python -m zavoz.service init-tenants \
    --organization lorp --organization demo_river_b \
    --tenant-tokens .local/stage7/roles.json
else
  echo "Existing role file preserved: .local/stage7/roles.json"
fi
echo "Setup complete. Run ./start.sh"
