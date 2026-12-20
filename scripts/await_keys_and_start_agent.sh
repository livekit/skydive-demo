#!/usr/bin/env bash
# Retry the 1Password read once a minute until Roy approves, then start the agent worker
# with the keys only in its environment. Exits as soon as the worker is up.
cd "$(dirname "$0")/.."
source .venv/bin/activate
export LIVEKIT_URL=ws://localhost:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
# The fast executor's model server (scripts/fast_up.sh writes it); a dead URL just leaves it off.
export SKY_FAST_URL=${SKY_FAST_URL:-$(cat out/fast/url 2>/dev/null)}
for i in $(seq 1 420); do
  if GOOGLE_API_KEY=$(security find-generic-password -s sky-demo-gemini -w 2>/dev/null || op read 'op://staging environment/inference/gemini_api_key' 2>/dev/null) &&
     DEEPGRAM_API_KEY=$(security find-generic-password -s sky-demo-deepgram -w 2>/dev/null || op read 'op://staging environment/inference/deepgram_api_key' 2>/dev/null); then
    export GOOGLE_API_KEY DEEPGRAM_API_KEY
    # Optional: the text brain can use Claude (SKY_TEXT_MODEL=claude-...).
    ANTHROPIC_API_KEY=$(security find-generic-password -s sky-demo-anthropic -w 2>/dev/null) && export ANTHROPIC_API_KEY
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
