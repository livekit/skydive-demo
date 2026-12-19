"""Model-free check of the computer client + browser backend over a real LiveKit room.

A fake agent subscribes to the screen track and sends commands by RPC, so the client, the
backend, the RPC path and the takeover guard are tested without any API key.

    python -m tests.check_client
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from livekit import rtc

from sky.browser import BrowserBackend
from sky.client import Computer, token
from sky.log import EventLog
from sky.protocol import RPC_ACT, RPC_STATE, RPC_STOP

URL = os.environ.get("LIVEKIT_URL", "ws://localhost:7880")
FORM = "file://" + str(Path(__file__).parent / "pages" / "form.html")


async def main() -> None:
    room_name = f"check-{int(time.time())}"
    out = Path("out/check"); out.mkdir(parents=True, exist_ok=True)
    pc = Computer(BrowserBackend(headless=True, start_url=FORM), room_name, EventLog(str(out / "client.jsonl")))
    await pc.start(URL, with_mic=False)

    agent = rtc.Room()
    frames: list[float] = []

    def on_track(track, pub, p):
        async def read():
            async for ev in rtc.VideoStream(track):
                frames.append(time.time())
        asyncio.create_task(read())

    agent.on("track_subscribed", on_track)
    await agent.connect(URL, token("agent-fake", room_name))
    await asyncio.sleep(3)

    async def act(lines, frame_ts=None):
        t0 = time.time()
        payload = {"cmd_id": f"c{len(results)}", "lines": lines, "frame_ts": frame_ts or time.time(),
                   "ready_ts": time.time(), "source": "check"}
        r = json.loads(await agent.local_participant.perform_rpc(
            destination_identity="computer", method=RPC_ACT, payload=json.dumps(payload), response_timeout=30))
        r["rtt_ms"] = round(1000 * (time.time() - t0))
        results.append(r)
        return r

    async def state():
        return json.loads(await agent.local_participant.perform_rpc(
            destination_identity="computer", method=RPC_STATE, payload=""))

    results: list[dict] = []
    checks = {}
    checks["frames_in_3s"] = len(frames)

    r = await act(['click "Full name"', 'type "Ada Lovelace"', 'click "Email address"',
                   'type "ada@example.com"', 'click "Track"'])
    s = await state()
    checks["fill_by_label"] = r["status"] == "ok" and s["fields"]["name"] == "Ada Lovelace" \
        and s["fields"]["email"] == "ada@example.com"
    checks["fill_rtt_ms"] = r["rtt_ms"]

    r = await act(['click "Full name"', 'type "Grace Hopper"'])
    s = await state()
    checks["type_replaces_field"] = s["fields"]["name"] == "Grace Hopper"
    await act(['click "Full name"', 'type "Ada Lovelace"'])

    r = await act(['click 500 500'])  # 0-1000 coordinates
    checks["click_coords"] = r["status"]

    r = await act(['click "No such button"'])
    checks["missing_label_is_error"] = r["status"] == "error" and "visible" in r["results"][-1]

    # Takeover: a user move after the frame the command was decided on → nack.
    stale = time.time()
    await asyncio.sleep(0.3)
    await pc.backend.simulate_user_input("input")
    await asyncio.sleep(0.3)
    r = await act(['click "Submit registration"'], frame_ts=stale)
    s = await state()
    checks["stale_command_nacked"] = r["status"] == "nack" and not s["submitted"]
    r = await act(['click "Track"'], frame_ts=time.time())
    checks["fresh_command_runs"] = r["status"] == "ok"

    # Esc twice → stop; anything decided before the stop is refused.
    before = time.time()
    await asyncio.sleep(0.2)
    t_esc = time.time()
    await pc.backend.simulate_user_input("stop")
    await asyncio.sleep(0.3)
    checks["esc_registered_ms"] = round(1000 * (pc.stop_ts - t_esc)) if pc.stop_ts else None
    r = await act(['click "Submit registration"'], frame_ts=before)
    checks["after_stop_nacked"] = r["status"] == "nack"

    # Input while a command is running must stop its remaining lines (verifier repro 1).
    await pc.backend.page.reload()
    await asyncio.sleep(1)
    pc.stop_ts = pc.last_input_ts = 0.0
    task = asyncio.create_task(act(['wait 1500', 'click "Submit registration"'], frame_ts=time.time()))
    await asyncio.sleep(0.5)
    await pc.backend.simulate_user_input("input")
    r = await task
    s = await state()
    checks["input_mid_command_stops_rest"] = r["status"] == "nack" and not s["submitted"]
    task = asyncio.create_task(act(['wait 1500', 'click "Submit registration"'], frame_ts=time.time()))
    await asyncio.sleep(0.5)
    t_esc = time.time()
    await pc.backend.simulate_user_input("stop")
    r = await task
    s = await state()
    checks["esc_mid_command_stops_rest"] = r["status"] == "nack" and not s["submitted"]
    checks["esc_cuts_running_line_ms"] = round(1000 * (time.time() - t_esc))
    # A real agent in the room answers the Esc with its own stop RPC a moment later, which
    # rightly refuses anything decided before it.
    await asyncio.sleep(0.5)
    # Our own clicks, keys and scrolls must not count as the user (no false takeovers).
    before_inputs = pc.last_input_ts
    r = await act(['click "Full name"', 'type "x"', 'press backspace', 'press escape', 'press escape',
                   'scroll down 1', 'click 500 500'], frame_ts=time.time())
    checks["own_actions_not_user"] = r["status"] == "ok" and pc.last_input_ts == before_inputs
    r = await act(['click "Training"'], frame_ts=time.time())
    s = await state()
    checks["select_option_by_name"] = r["status"] == "ok" and s["fields"]["track"] == "Training"

    # Instant-style command latency: RPC round trip for a scroll on a long page.
    await act(['open https://en.wikipedia.org/wiki/WebRTC'])
    await asyncio.sleep(2)
    rtts = []
    for _ in range(5):
        r = await act(['scroll down 1'])
        rtts.append(r["rtt_ms"])
    s = await state()
    checks["scroll_rtts_ms"] = rtts
    checks["scrolled"] = s["scroll_y"] > 0

    n0 = len(frames); await asyncio.sleep(4)
    checks["idle_fps"] = round((len(frames) - n0) / 4, 2)

    stop = await agent.local_participant.perform_rpc(destination_identity="computer", method=RPC_STOP, payload="check")
    checks["stop_rpc"] = stop
    print(json.dumps(checks, indent=1))
    (out / "checks.json").write_text(json.dumps(checks, indent=1))
    await agent.disconnect()
    await pc.close()


if __name__ == "__main__":
    asyncio.run(main())
