#!/usr/bin/env bash
# Start the fast executor's model server on a Modal H200 in Japan and write its URL to
# out/fast/url, where the agent worker picks it up. The GPU stops after MINUTES (default 120),
# or at once with: pkill -f modal_fast/serve.py
# SKY_FAST_MODEL=holo31-4b serves the 4B instead of Holo4-35B-A3B (better at multi-step goals).
cd "$(dirname "$0")/.."
LOG=out/fast/serve-$(date -u +%H%M%S).log
rm -f out/fast/url
nohup uvx modal run -e benchmarking modal_fast/serve.py --model "${SKY_FAST_MODEL:-holo4-a3b}" \
  --minutes "${MINUTES:-120}" --reps 1 > "$LOG" 2>&1 &
PID=$!
echo "$(date -u +%H:%M:%S) GPU requested (modal pid $PID, log $LOG); Japan can take ~20 min"
until grep -q '^TUNNEL ' "$LOG"; do
  kill -0 $PID 2>/dev/null || { tail -5 "$LOG"; exit 1; }
  sleep 5
done
grep '^TUNNEL ' "$LOG" | tail -1 | cut -d' ' -f2 > out/fast/url
echo "$(date -u +%H:%M:%S) up: $(cat out/fast/url)"
