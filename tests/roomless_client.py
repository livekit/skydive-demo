"""python -m sky.client in a room that connects nowhere, for tests/test_ctrl_c.py. With --fake-backend
it has no screen either; without, the desktop backend captures the screen and listens to input as usual."""

import asyncio
import sys

from livekit import rtc

from sky import client


class Participant:
    async def publish_track(self, *_):
        pass

    def register_rpc_method(self, *_):
        pass

    async def publish_data(self, *_, **__):
        pass


class Room:
    local_participant = Participant()

    async def connect(self, *_):
        pass

    def register_text_stream_handler(self, *_):
        pass

    async def disconnect(self):
        print("disconnected", flush=True)


class Backend:
    kind = "browser"

    async def start(self, on_frame, on_user_input):
        pass

    async def close(self):
        pass


rtc.Room = Room
if "--fake-backend" in sys.argv:
    sys.argv.remove("--fake-backend")
    client.make_backend = lambda args: Backend()
try:
    asyncio.run(client.main())
except KeyboardInterrupt:
    pass
