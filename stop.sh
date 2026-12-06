#!/usr/bin/env bash
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
run_dir=.local/run
for pid_file in backend.pid frontend.pid; do
  file="$run_dir/$pid_file"
  if [[ -f "$file" ]]; then
    pid=$(cat "$file")
    if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
    fi
    rm -f "$file"
  fi
done
if command -v lsof >/dev/null 2>&1; then
  for port in 8765 5173; do
    while IFS= read -r pid; do
      [[ -n "$pid" ]] && kill "$pid" 2>/dev/null || true
    done < <(lsof -ti tcp:"$port" 2>/dev/null)
  done
fi
echo "Zavozu Byt! services stopped."
