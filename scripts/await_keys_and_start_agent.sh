#!/usr/bin/env bash
# Retry the 1Password read once a minute until Roy approves, then start the agent worker
# with the keys only in its environment. Exits as soon as the worker is up.
cd "$(dirname "$0")/.."
source .venv/bin/activate
export LIVEKIT_URL=ws://localhost:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
for i in $(seq 1 420); do
  if GOOGLE_API_KEY=$(op read 'op://staging environment/inference/gemini_api_key' 2>/dev/null) &&
     DEEPGRAM_API_KEY=$(op read 'op://staging environment/inference/deepgram_api_key' 2>/dev/null); then
    export GOOGLE_API_KEY DEEPGRAM_API_KEY
    pkill -f "sky.agent start" && sleep 3
    nohup python -m sky.agent start > out/agent.log 2>&1 &
    sleep 8
    echo "agent started after $i tries at $(date -u +%H:%M:%S)"; tail -3 out/agent.log
    exit 0
  fi
  sleep 60
done
echo "gave up waiting for 1Password"
