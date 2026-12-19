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

from sky.browser import BAR, BrowserBackend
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
    captured: list[float] = []  # each frame's capture time, as the agent reads it

    def on_track(track, pub, p):
        async def read():
            async for ev in rtc.VideoStream(track):
                frames.append(time.time())
                if ev.metadata:  # the first frames can come without it
                    captured.append(ev.metadata.user_timestamp / 1e6)
        asyncio.create_task(read())

    agent.on("track_subscribed", on_track)
    await agent.connect(URL, token("agent-fake", room_name))
    await asyncio.sleep(3)

    async def act(lines, frame_ts=None, source="check", ok_id=None):
        t0 = time.time()
        payload = {"cmd_id": f"c{len(results)}", "lines": lines, "frame_ts": frame_ts or time.time(),
                   "ready_ts": time.time(), "source": source, "ok_id": ok_id}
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

    # A click by coordinates decided on a frame that no longer shows what is at the point is refused,
    # and so is a fast-executor click on the page's background; the executor then looks again.
    page = pc.backend.page
    w, h = pc.frame_size
    box = await page.evaluate("() => { const r = document.querySelector('label[for=email]').getBoundingClientRect();"
                              " return [r.left + 20, r.top + r.height / 2]; }")
    at = f"click {box[0] / w * 1000:.0f} {(box[1] + BAR) / h * 1000:.0f}"
    await asyncio.sleep(0.3)
    seen = captured[-1]
    await page.evaluate("() => document.querySelector('label[for=email]').style.visibility = 'hidden'")
    await asyncio.sleep(0.3)
    r = await act([at], frame_ts=seen, source="fast")
    checks["stale_spot_refused"] = r["status"] == "error" and "changed after the frame" in r["results"][0]
    await page.evaluate("() => document.querySelector('label[for=email]').style.visibility = ''")
    await asyncio.sleep(0.3)
    r = await act([at], frame_ts=captured[-1], source="fast")
    checks["same_spot_runs"] = r["status"] == "ok"
    r = await act([f"click 30 {(400 + BAR) / h * 1000:.0f}"], source="fast")
    checks["fast_background_refused"] = r["status"] == "error" and "nothing to click there" in r["results"][0]
    checks["spot_check_ms_max"] = max(e.get("spot_ms", 0) for e in map(json.loads, open(out / "client.jsonl"))
                                      if e["kind"] in ("action", "action_error") and e.get("spot_ms") is not None)

    # Model and fast-executor clicks that would submit, send, buy or delete need the user's yes.
    box = await page.evaluate("() => { const r = document.querySelector('button[type=submit]').getBoundingClientRect();"
                              " return [r.left + r.width / 2, r.top + r.height / 2]; }")
    submit_xy = f"click {box[0] / w * 1000:.0f} {(box[1] + BAR) / h * 1000:.0f}"
    guarded = {}
    for name, lines, source in [("submit_by_label", ['click "Submit registration"'], "fast"),
                                ("submit_by_coords", [submit_xy], "model"),
                                ("enter_in_form", ['click "Full name"', 'type "Ada"', 'press enter'], "fast")]:
        r = await act(lines, source=source)
        s = await state()
        guarded[name] = r["status"] == "needs_ok" and not s["submitted"]
    checks["enter_in_form_ran_lines_before_it"] = s["fields"]["name"] == "Ada"
    await page.evaluate("() => document.body.insertAdjacentHTML('beforeend',"
                        " '<button onclick=\"window.__deleted = true\">Delete account</button>')")
    r = await act(['click "Delete account"'], source="model")
    guarded["risky_word_outside_form"] = r["status"] == "needs_ok" and not await page.evaluate("() => !!window.__deleted")
    # A pay button inside an iframe, as payment providers embed them.
    await page.evaluate("""() => document.body.insertAdjacentHTML('afterbegin', '<iframe id="pay" style="position:fixed;'
        + 'left:20px;top:20px;width:220px;height:90px;border:0" srcdoc="<button style=\\'width:200px;height:60px\\' '
        + 'onclick=\\'parent.__paid = true\\'>Pay now</button>"></iframe>')""")
    await asyncio.sleep(0.5)
    r = await act([f"click {120 / w * 1000:.0f} {(50 + BAR) / h * 1000:.0f}"], source="fast")
    guarded["pay_button_in_iframe"] = r["status"] == "needs_ok" and not await page.evaluate("() => !!window.__paid")
    await page.evaluate("() => document.getElementById('pay').remove()")
    checks["guarded"] = guarded
    asked = await act([submit_xy], source="model")
    r = await act([submit_xy], source="model", ok_id=asked["ok_id"])
    checks["submit_runs_after_ok"] = r["status"] == "ok" and (await state())["submitted"]
    r = await act([submit_xy], source="model", ok_id=asked["ok_id"])
    checks["ok_is_spent_after_one_use"] = r["status"] == "needs_ok" and r["ok_id"] != asked["ok_id"]
    # On the yes only the held line and those after it run: the dinner box is ticked once, not twice.
    await page.reload()
    await asyncio.sleep(1)
    lines = ['click "Full name"', 'type "Ada"', 'click "I\'ll join the dinner"', 'click "Submit registration"']
    asked = await act(lines, source="model")
    r = await act(lines, source="model", ok_id=asked["ok_id"])
    s = await state()
    checks["yes_runs_from_the_held_line"] = (asked["status"] == "needs_ok" and r["status"] == "ok" and len(r["results"]) == 1
                                             and s["submitted"] and s["fields"]["dinner"] is True)

    # Only the agent drives the computer: the person's voice page, or anyone else in the room, may not.
    # Anyone may stop it, though (checked last below, since a stop refuses everything decided before it).
    other = rtc.Room()
    await other.connect(URL, token("user", room_name))
    refused = []
    for method in (RPC_ACT, RPC_STATE):
        try:
            await other.local_participant.perform_rpc(destination_identity="computer", method=method, payload=json.dumps(
                {"cmd_id": "u", "lines": ["scroll down 1"], "frame_ts": time.time(), "source": "instant"}))
        except rtc.RpcError:
            refused.append(method)
    checks["non_agent_refused"] = refused == [RPC_ACT, RPC_STATE]
    await other.disconnect()
    r = await act(['click "Submit registration"'], source="instant")
    checks["instant_carries_only_fixed_lines"] = r["status"] == "error"

    await page.evaluate("() => document.activeElement.blur()")
    r = await act(['type "x"'], source="fast")
    checks["type_without_focus_fails"] = r["status"] == "error" and "nothing editable" in r["results"][-1]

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

    # Enter in a search form is no submission to ask about.
    await act(['open https://en.wikipedia.org/wiki/WebRTC'])
    await asyncio.sleep(2)
    r = await act(['click "Search Wikipedia"', 'type "Opus codec"', 'press enter'], source="model")
    replied = time.time()
    await asyncio.sleep(2)
    checks["search_enter_runs"] = r["status"] == "ok" and "WebRTC" not in (await state())["url"]
    # A command that loads a page ends with that page on screen, and a frame of it right behind.
    checks["loaded_page_shown"] = bool(r["shown_ts"]) and any(replied <= t < replied + 0.2 for t in frames)

    stop = await agent.local_participant.perform_rpc(destination_identity="computer", method=RPC_STOP, payload="check")
    checks["stop_rpc"] = stop
    person = rtc.Room()
    await person.connect(URL, token("user", room_name))
    checks["anyone_may_stop"] = await person.local_participant.perform_rpc(
        destination_identity="computer", method=RPC_STOP, payload="page") == "stopped"
    await person.disconnect()
    print(json.dumps(checks, indent=1))
    (out / "checks.json").write_text(json.dumps(checks, indent=1))
    await agent.disconnect()
    await pc.close()


if __name__ == "__main__":
    asyncio.run(main())
