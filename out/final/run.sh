#!/bin/bash
# Final live measurements (lead), in blocks; each block takes the shared lock and leaves the worker on the default brain.
cd /Users/roy/Desktop/livekit/skydive-demo && source .venv/bin/activate
LOG=out/final/run.log
lock() { until mkdir out/.live.lock 2>/dev/null; do sleep 15; done; echo "$(date -u +%T) lock: $1" >> $LOG; }
unlock() { scripts/await_keys_and_start_agent.sh >/dev/null 2>&1; sleep 5; rmdir out/.live.lock; echo "$(date -u +%T) unlock: $1" >> $LOG; }
text() { SKY_BRAIN=text scripts/await_keys_and_start_agent.sh >/dev/null 2>&1; sleep 5; }

lock gpu
scripts/fast_down.sh >/dev/null 2>&1
SKY_FAST_GPU=H100 MINUTES=240 scripts/fast_up.sh >> $LOG 2>&1
curl -sf -m 8 "$(cat out/fast/url)/health" >/dev/null && echo "$(date -u +%T) GPU up" >> $LOG || echo "$(date -u +%T) GPU NOT up" >> $LOG
unlock gpu

lock text-v8; text
python out/verify8/run8.py v8take v8okay v8next v8prize v8snake v8never v8stopmid --runs 2 --out out/final/text-v8 >> $LOG 2>&1
unlock text-v8

lock text-std; text
python -m tests.run_task t1 t2 t3 t4 t5 t2y t2n tignore --runs 3 --out out/final/text-std >> $LOG 2>&1
unlock text-std

lock text-more; text
python -m tests.run_task ticon ticon-del t9reuse t2ytake t9trash --runs 2 --out out/final/text-more >> $LOG 2>&1
python -m tests.run_task t7 --runs 3 --out out/final/text-t7 >> $LOG 2>&1
unlock text-more

lock live
python out/verify8/run8.py v8take v8okay v8next --runs 2 --out out/final/live-v8 >> $LOG 2>&1
python -m tests.run_task t1 t2 t3 t4 t5 t6 t2y t2n --runs 2 --out out/final/live-std >> $LOG 2>&1
python -m tests.run_task tcal ticon ticon-bold ticon-del --runs 3 --out out/final/live-acc >> $LOG 2>&1
python -m tests.run_task t7 --runs 3 --out out/final/live-t7 >> $LOG 2>&1
unlock live
echo "$(date -u +%T) all done" >> $LOG
