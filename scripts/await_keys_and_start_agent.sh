#!/usr/bin/env bash
# Retry the 1Password read once a minute until Roy approves, then start the agent worker
# with the keys only in its environment. Exits as soon as the worker is up.
set +x
cd "$(dirname "$0")/.."
source .venv/bin/activate
export LIVEKIT_URL=ws://localhost:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
for i in $(seq 1 420); do
  if source ./env.sh; then
    # Stop only this repo's worker (other checkouts run their own); it drains its rooms before
    # exiting, and the new one listens on its own port.
    for pid in $(pgrep -f "sky.agent start"); do
      [ "$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')" = "$PWD" ] && kill "$pid"
    done
    nohup python -m sky.agent start > "out/agent-$(date +%H%M%S).log" 2>&1 &
    sleep 8
    echo "agent started after $i tries at $(date -u +%H:%M:%S), fast executor: ${SKY_FAST_URL:-off}"
    tail -3 "$(ls -t out/agent-*.log | head -1)"
    exit 0
  fi
  sleep 60
done
echo "gave up waiting for 1Password"
