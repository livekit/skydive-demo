"""Serves the voice page, mints a token for the person talking (identity "user"), and makes
sure an agent is in the room."""

import asyncio
import json
import os
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from livekit import api

from sky.client import token

ROOM = os.environ.get("SKY_ROOM", "skydive")
PORT = int(os.environ.get("SKY_WEB_PORT", "8765"))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(Path(__file__).parent), **kw)

    def do_GET(self):
        if self.path == "/token":
            body = json.dumps({"url": os.environ.get("LIVEKIT_URL", "ws://localhost:7880"),
                               "token": token("user", ROOM)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *a):
        pass


async def keep_agent() -> None:
    # The server dispatches the agent once, when the room is created, and skips it when the
    # worker reports a busy CPU. Ask again while the room has people but no agent.
    url = os.environ.get("LIVEKIT_URL", "ws://localhost:7880").replace("ws", "http", 1)
    async with api.LiveKitAPI(url, os.environ.get("LIVEKIT_API_KEY", "devkey"),
                              os.environ.get("LIVEKIT_API_SECRET", "secret")) as lk:
        while True:
            await asyncio.sleep(3)
            try:
                people = (await lk.room.list_participants(api.ListParticipantsRequest(room=ROOM))).participants
            except Exception:
                continue  # no room yet, or the server is restarting
            if (people and time.time() - min(p.joined_at for p in people) > 5
                    and not any(p.kind == api.ParticipantInfo.Kind.AGENT for p in people)):
                await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(room=ROOM, agent_name=""))
                print(f"no agent in {ROOM!r}; dispatched one", flush=True)
                await asyncio.sleep(5)


if __name__ == "__main__":
    print(f"voice page: http://localhost:{PORT}", flush=True)
    threading.Thread(target=asyncio.run, args=(keep_agent(),), daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
