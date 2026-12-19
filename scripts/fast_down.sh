#!/usr/bin/env bash
# Stop the fast executor's GPU (started by scripts/fast_up.sh) now, and forget its URL so new
# sessions run without it. Killing the local `modal run` alone left the container up for minutes.
cd "$(dirname "$0")/.."
LOG=$(ls -t out/fast/serve-*.log | head -1)
uvx modal app stop -y -e benchmarking "$(grep -o 'ap-[A-Za-z0-9]*' "$LOG" | head -1)"
pkill -f modal_fast/serve.py
rm -f out/fast/url
echo "$(date -u +%H:%M:%S) GPU stopped"
