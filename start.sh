#!/usr/bin/env bash
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

run_dir=.local/run
mkdir -p "$run_dir"
roles=.local/stage7/roles.json
db=.local/stage7/db
backend_port=8765
frontend_port=5173

if [[ ! -f "$roles" ]]; then
  echo "First run ./setup.sh" >&2
  exit 1
fi
open_app() {
  if command -v xdg-open >/dev/null 2>&1; then xdg-open "http://127.0.0.1:$frontend_port" >/dev/null 2>&1 &
  elif command -v open >/dev/null 2>&1; then open "http://127.0.0.1:$frontend_port"
  fi
}
if curl -fsS "http://127.0.0.1:$backend_port/health" >/dev/null 2>&1 &&
   curl -fsS "http://127.0.0.1:$frontend_port/" >/dev/null 2>&1; then
  echo "Zavozu Byt! is already running: http://127.0.0.1:$frontend_port"
  open_app
  exit 0
fi

if [[ -x .venv/bin/python ]]; then
  python=.venv/bin/python
elif [[ -x .venv/Scripts/python.exe ]]; then
  python=.venv/Scripts/python.exe
elif command -v python3 >/dev/null 2>&1; then
  python=python3
else
  python=$(command -v python)
fi

"$python" -m zavoz.service serve-tenants --port "$backend_port" \
  --tenant-tokens "$roles" --state-dir "$db" > "$run_dir/backend.log" 2>&1 &
backend_pid=$!
echo "$backend_pid" > "$run_dir/backend.pid"
npm --prefix frontend run dev -- --host 127.0.0.1 --port "$frontend_port" > "$run_dir/frontend.log" 2>&1 &
frontend_pid=$!
echo "$frontend_pid" > "$run_dir/frontend.pid"

cleanup_on_error() {
  kill "$frontend_pid" "$backend_pid" 2>/dev/null || true
  rm -f "$run_dir/frontend.pid" "$run_dir/backend.pid"
}
trap cleanup_on_error ERR
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$backend_port/health" >/dev/null 2>&1 &&
     curl -fsS "http://127.0.0.1:$frontend_port/" >/dev/null 2>&1; then
    trap - ERR
    open_app
    echo "Zavozu Byt! is running: http://127.0.0.1:$frontend_port"
    exit 0
  fi
  sleep 0.5
done
echo "Services did not become ready." >&2
cat "$run_dir/backend.log" "$run_dir/frontend.log" >&2
cleanup_on_error
exit 1
