"""Model-free check of the latency panel: a computer client in a d-* room, the voice page in
headless Chromium, and a stand-in agent sending commands. Each command that ran must show up
as a panel row with the computer's own timings; a refused one must not.

    python -m web.check_panel        (needs client_patch.diff applied: the timing events)
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from livekit import api, rtc
from playwright.async_api import async_playwright

ROOM = f"d-panel-{int(time.time()) % 100000}"
os.environ["SKY_ROOM"] = ROOM

from sky.browser import BrowserBackend  # noqa: E402
from sky.client import Computer, token  # noqa: E402
from sky.log import EventLog  # noqa: E402
from sky.protocol import RPC_ACT  # noqa: E402
from web.server import Handler  # noqa: E402

URL = "ws://localhost:7880"
FORM = "file://" + str(Path(__file__).resolve().parent.parent / "tests" / "pages" / "form.html")
OUT = Path("out/delegate/check_panel")

ROWS_JS = "() => [...document.querySelectorAll('#lat-rows tr')].map(r => [...r.cells].map(c => [c.textContent, c.className]))"


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    pc = Computer(BrowserBackend(headless=True, start_url=FORM), ROOM, EventLog(str(OUT / "client.jsonl")))
    await pc.start(URL, with_mic=False)
    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    agent = rtc.Room()
    await agent.connect(URL, token("agent-fake", ROOM))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1200, "height": 950})
        await page.goto(f"http://localhost:{web.server_port}/")
        await page.click("#join")
        await page.wait_for_function("() => room && [...room.remoteParticipants.values()].some(p => p.identity === 'computer')")
        await asyncio.sleep(1)

        async def act(lines, source, age_s):
            ready = time.time()
            payload = {"cmd_id": f"c{time.time_ns() % 10**6}", "lines": lines, "frame_ts": ready - age_s,
                       "ready_ts": ready, "source": source}
            reply = await agent.local_participant.perform_rpc(
                destination_identity="computer", method=RPC_ACT, payload=json.dumps(payload), response_timeout=30)
            return {**json.loads(reply), "lines": lines, "source": source}

        sent = [await act(["scroll down 1"], "instant", 0.0),
                await act(['click "Full name"', 'type "Ada"'], "model", 0.15),
                await act(["wait 200"], "fast", 0.25)]
        pc.last_input_ts = time.time()  # the user took over: the next command, decided earlier, is refused
        refused = await act(['click "Track"'], "model", 0.5)
        await asyncio.sleep(0.6)
        sent.append(await act(["scroll up 1"], "model", 0.4))
        await asyncio.sleep(1)
        rows = (await page.evaluate(ROWS_JS))[::-1]  # oldest first
        p50 = await page.text_content("#lat-p50"), await page.get_attribute("#lat-p50", "class")
        if rows:  # without timing events the panel stays hidden
            await page.locator("#lat").screenshot(path=str(OUT / "panel.png"))
        await browser.close()
    await agent.disconnect()
    await pc.close()
    web.shutdown()
    async with api.LiveKitAPI("http://localhost:7880", "devkey", "secret") as lk:
        await lk.room.delete_room(api.DeleteRoomRequest(room=ROOM))

    ran = [r for r in sent if r["status"] != "nack"]
    tone = lambda ms: "g" if ms <= 200 else "y" if ms <= 300 else "r"  # noqa: E731
    expect = [[r["timing"]["capture_to_ready_ms"] + r["timing"]["ready_to_start_ms"], r["source"], "; ".join(r["lines"]),
               r["timing"]["capture_to_ready_ms"], r["timing"]["ready_to_start_ms"], r["timing"]["execution_ms"]]
              for r in ran]
    got = [[int(c[0][0])] + [c[1][0]] + [c[2][0]] + [int(x[0]) for x in c[3:]] for c in rows]
    checks = {
        "refused_was_nack": refused["status"] == "nack",
        "one_row_per_command_that_ran": len(rows) == len(ran) == 4,
        # screen → action is measured from start, the split from rounded parts: allow 1 ms.
        "rows_match_computer_timings": all(abs(g[0] - e[0]) <= 1 and g[1:] == e[1:] for g, e in zip(got, expect)),
        "row_colors": all(c[0][1] == tone(int(c[0][0])) for c in rows),
        "p50": len(got) == 4 and p50[0] == str(sorted(g[0] for g in got)[1]) and p50[1] == tone(int(p50[0])),
    }
    print(json.dumps({"rows": got, "expected": expect, "p50": p50, "checks": checks}, indent=1))
    (OUT / "checks.json").write_text(json.dumps(checks, indent=1))
    print("summary", json.dumps(checks))


if __name__ == "__main__":
    asyncio.run(main())
