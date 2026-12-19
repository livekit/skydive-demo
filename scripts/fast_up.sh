#!/usr/bin/env bash
# Start the fast executor's model server on a Modal H200 in Japan and write its URL to
# out/fast/url, where the agent worker picks it up. The GPU stops after MINUTES (default 120),
# or at once with scripts/fast_down.sh.
# SKY_FAST_MODEL=holo31-4b serves the 4B instead of Holo4-35B-A3B (better at multi-step goals).
# SKY_FAST_GPU=H100 asks for an H100: H200s in Japan were not to be had for 40 min (12-19), H100s in 8.
cd "$(dirname "$0")/.."
LOG=out/fast/serve-$(date -u +%H%M%S).log
rm -f out/fast/url
# CUDA graphs up to 2048 tokens cover a whole frame's prefill (~1300 tokens); vLLM's default here
# stops at 8, and the first token then took 149 ms instead of 107 (Holo4, H100, from this Mac).
nohup uvx modal run -e benchmarking modal_fast/serve.py --model "${SKY_FAST_MODEL:-holo4-a3b}" \
  --minutes "${MINUTES:-120}" --reps 1 \
  --extra '--compilation-config={"cudagraph_capture_sizes":[1,2,4,8,16,32,64,128,256,512,1024,1536,2048]}' \
  > "$LOG" 2>&1 &
PID=$!
echo "$(date -u +%H:%M:%S) GPU requested (modal pid $PID, log $LOG); Japan can take ~20 min"
until grep -q '^TUNNEL ' "$LOG"; do
  kill -0 $PID 2>/dev/null || { tail -5 "$LOG"; exit 1; }
  sleep 5
done
grep '^TUNNEL ' "$LOG" | tail -1 | cut -d' ' -f2 > out/fast/url
echo "$(date -u +%H:%M:%S) up: $(cat out/fast/url)"
