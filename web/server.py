"""Serves the voice page and mints a token for the person talking (identity "user")."""

import json
import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


if __name__ == "__main__":
    print(f"voice page: http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
