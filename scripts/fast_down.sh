#!/usr/bin/env bash
# Stop the fast executor's GPU (started by scripts/fast_up.sh) now, and forget its URL so new
# sessions run without it. Killing the local `modal run` alone left the container up for minutes.
cd "$(dirname "$0")/.."
LOG=$(ls -t out/fast/serve-*.log | head -1)
uvx modal app stop -y -e benchmarking "$(grep -o 'ap-[A-Za-z0-9]*' "$LOG" | head -1)"
# Only this checkout's: another one may run its own GPU.
for pid in $(pgrep -f modal_fast/serve.py); do
  [ "$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')" = "$(pwd -P)" ] && kill "$pid"
done
rm -f out/fast/url
echo "$(date -u +%H:%M:%S) GPU stopped"
