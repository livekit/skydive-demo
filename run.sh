#!/usr/bin/env bash
# Start the whole demo on this Mac:  ./run.sh browser   or   ./run.sh desktop
# Then open http://localhost:8765, press "Start talking" and talk.
set -euo pipefail
cd "$(dirname "$0")"
MODE=${1:-browser}
source .venv/bin/activate
source env.sh
mkdir -p out/live

pgrep -f "livekit-server --dev" >/dev/null || { livekit-server --dev > out/server.log 2>&1 & sleep 1; }
pgrep -f "sky.agent start" >/dev/null || { python -m sky.agent start > out/agent.log 2>&1 & }
python -m web.server > out/web.log 2>&1 &
WEB=$!
trap 'kill $WEB 2>/dev/null' EXIT

if [ "$MODE" = desktop ]; then
  python -m sky.desktop --check
fi
# Agents are auto-dispatched only when a room is created, so start from a fresh room.
python -c "
import asyncio
from livekit import api
async def main():
    lk = api.LiveKitAPI('http://localhost:7880', 'devkey', 'secret')
    await lk.room.delete_room(api.DeleteRoomRequest(room='skydive'))
    await lk.aclose()
asyncio.run(main())" 2>/dev/null || true
echo "voice page: http://localhost:8765"
python -m sky.client --backend "$MODE" --room skydive --start-url https://www.google.com --log out/live/client.jsonl
