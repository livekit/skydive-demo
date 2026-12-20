#!/usr/bin/env bash
# Start the whole demo on this Mac:  ./run.sh browser   or   ./run.sh desktop
# Then open http://localhost:8765, press "Start talking" and talk. Ctrl-C stops the page and
# the computer; the LiveKit server and the agent keep running for the next start.
# Extra arguments go to the computer client, e.g.  ./run.sh browser --headless --record-dir out/rec
set -euo pipefail
cd "$(dirname "$0")"
trap exit INT TERM HUP
# A shell started with SIGINT ignored (a background job of another script) can neither trap nor reset
# it, so the trap above does not take and all it starts ignore Ctrl-C too: start over with SIGINT reset.
[ -n "$(trap -p INT)" ] || exec .venv/bin/python -c \
  'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execv(sys.argv[1], sys.argv[1:])' ./run.sh "$@"
MODE=${1:-browser}
shift || true
export SKY_ROOM=${SKY_ROOM:-skydive} SKY_WEB_PORT=${SKY_WEB_PORT:-8765}
export LIVEKIT_URL=ws://localhost:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
source .venv/bin/activate
mkdir -p out/live

pgrep -f "livekit-server --dev" >/dev/null || { livekit-server --dev > out/server.log 2>&1 & sleep 1; }
# env.sh asks 1Password for the model keys, so only when the agent has to be started.
pgrep -f "sky.agent start" >/dev/null || { (source env.sh; exec python -m sky.agent start) > out/agent.log 2>&1 & }

# A computer or page server left from an earlier start would hold the room or the port.
# SIGINT, like Ctrl-C, lets the old computer close its browser.
pkill -INT -f "sky.client .*--room $SKY_ROOM( |$)" || true
for pid in $(lsof -ti "tcp:$SKY_WEB_PORT" -sTCP:LISTEN || true); do
  # The old run's page server may be exiting right now: gone (empty) or shown as "(python3.12)".
  cmd=$(ps -o command= -p "$pid" || true)
  case $cmd in
    ""|"("*|*web.server*) kill "$pid" 2>/dev/null || true ;;
    *) echo "port $SKY_WEB_PORT is taken by: $cmd"; exit 1 ;;
  esac
done
for _ in $(seq 50); do
  pgrep -f "sky.client .*--room $SKY_ROOM( |$)" >/dev/null || lsof -ti "tcp:$SKY_WEB_PORT" -sTCP:LISTEN >/dev/null || break
  sleep 0.2
done
pkill -KILL -f "sky.client .*--room $SKY_ROOM( |$)" || true

# The agent is dispatched only when a room is created, so start from a fresh room.
python -c "
import asyncio, os
from livekit import api
async def main():
    async with api.LiveKitAPI('http://localhost:7880', 'devkey', 'secret') as lk:
        await lk.room.delete_room(api.DeleteRoomRequest(room=os.environ['SKY_ROOM']))
asyncio.run(main())" 2>/dev/null || true

# Job control puts each background process in its own process group, so Ctrl-C reaches only
# this script. The client then gets SIGINT alone and closes its browser itself; with the
# terminal's SIGINT, Playwright's driver dies under it (traceback, unsaved recording).
set -m
CLIENT=
python -m web.server > out/web.log 2>&1 &
WEB=$!
# The computer must not stay usable after Ctrl-C, even when its close hangs: after 3 s it is killed.
stop() {
  set +e
  if [ -n "$CLIENT" ]; then
    kill -INT $CLIENT 2>/dev/null
    for _ in $(seq 30); do kill -0 $CLIENT 2>/dev/null || break; sleep 0.1; done
    kill -KILL -$CLIENT 2>/dev/null  # the group: a killed client's Playwright driver would outlive it
    wait $CLIENT
  fi
  kill $WEB 2>/dev/null
}
trap stop EXIT
echo "voice page: http://localhost:$SKY_WEB_PORT"
if [ "$MODE" = desktop ]; then
  # Without all three permissions the computer cannot see, act or notice a takeover.
  python -m sky.desktop --check || exit 1
fi
python -m sky.client --backend "$MODE" --room "$SKY_ROOM" --start-url https://www.google.com \
  --log out/live/client.jsonl "$@" &
CLIENT=$!
set +m  # groups are set; skip bash's job notices
if [ "${SKY_OPEN_PAGE:-1}" = 1 ]; then
  for _ in $(seq 50); do lsof -ti "tcp:$SKY_WEB_PORT" -sTCP:LISTEN >/dev/null && break; sleep 0.1; done
  open "http://localhost:$SKY_WEB_PORT"
fi
wait $CLIENT
