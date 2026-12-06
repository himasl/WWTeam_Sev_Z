#!/usr/bin/env bash
set -euo pipefail

src=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$src")
case "${1:-montage}" in
  montage) recorder=capture.mjs ;;
  browser) recorder=capture-browser.mjs ;;
  *) echo "Usage: $0 [montage|browser]" >&2; exit 2 ;;
esac
cd "$root"
work=$(mktemp -d)
assets=${DEMO_ASSETS:-"${TMPDIR:-/tmp}/zavoz-video-work/assets"}
backend=${DEMO_BACKEND_PORT:-19365}
frontend=${DEMO_FRONTEND_PORT:-19373}
if [[ -n ${ZAVOZ_PYTHON:-} ]]; then
  python=$ZAVOZ_PYTHON
elif [[ -x "$root/.venv/bin/python" ]]; then
  python="$root/.venv/bin/python"
elif [[ -x "$root/.venv/Scripts/python.exe" ]]; then
  python="$root/.venv/Scripts/python.exe"
else
  python=$(command -v python3 || command -v python)
fi
umask 077

cleanup() {
  if [[ -n ${frontend_pid:-} ]]; then kill "$frontend_pid" 2>/dev/null || true; fi
  if [[ -n ${backend_pid:-} ]]; then kill "$backend_pid" 2>/dev/null || true; fi
  wait "${frontend_pid:-}" "${backend_pid:-}" 2>/dev/null || true
  rm -rf "$work"
}
trap cleanup EXIT

export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
"$python" -m research.stage9_multimodal > "$work/computed.json"
"$python" - "$work/computed.json" <<'PY'
import json
import sys
from pathlib import Path

fresh = json.loads(Path(sys.argv[1]).read_text())["corrected_replay"]
stored = json.loads(Path("research/results_stage9/multimodal.json").read_text())["corrected_replay"]
assert fresh == stored, "Fresh independent calculation differs from the stored UI scenario"
PY

"$python" -m zavoz.service init-tenants --organization lorp --tenant-tokens "$work/roles.json"
"$python" -m zavoz.service serve-tenants --port "$backend" \
  --tenant-tokens "$work/roles.json" --state-dir "$work/db" > "$work/backend.log" 2>&1 &
backend_pid=$!
ZAVOZ_BACKEND_PORT="$backend" node "$root/frontend/node_modules/vite/bin/vite.js" "$root/frontend" \
  --config "$root/frontend/vite.config.ts" --host 127.0.0.1 --port "$frontend" > "$work/frontend.log" 2>&1 &
frontend_pid=$!

base="http://127.0.0.1:$frontend"
for (( attempt=0; attempt<100; attempt++ )); do
  if ! kill -0 "$frontend_pid" "$backend_pid" 2>/dev/null; then
    cat "$work/backend.log" "$work/frontend.log" >&2
    exit 1
  fi
  if /usr/bin/curl -fsS "$base/health" >/dev/null 2>&1; then
    DEMO_URL="$base" DEMO_ROLES="$work/roles.json" DEMO_ASSETS="$assets" node "$src/$recorder"
    exit 0
  fi
  sleep 0.3
done
cat "$work/backend.log" "$work/frontend.log" >&2
exit 1
