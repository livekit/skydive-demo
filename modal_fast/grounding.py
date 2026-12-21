"""Build the grounding set from the demo's own pages, as the agent sees them: frames decoded
from the screen track, ground truth from the DOM.

Each item is one screenshot, a goal, what was done so far and what counts as right:
a click inside a box (0-1000 frame coordinates), or a verb (type / press / done / wait).

    python -m modal_fast.grounding            → out/fast/grounding/{items.jsonl, *.jpg}
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from livekit import rtc

from sky.browser import BAR, BrowserBackend
from sky.client import Computer, token
from sky.log import EventLog
from sky.protocol import parse_line
from tests.profile_path import URL, jpeg, page_url, private_room

OUT = Path("out/fast/grounding")
FORM = "file://" + str((Path(__file__).parent.parent / "tests" / "pages" / "form.html").resolve())
W, H = 1280, 800 + BAR

BOX_JS = """(sel) => { const e = document.querySelector(sel); if (!e) return null;
  const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }"""

# Visible, unambiguous one-line links whose centre is not covered by something else.
LINKS_JS = """(n) => {
  const count = {}; const all = [...document.querySelectorAll('a')];
  for (const a of all) { const t = a.innerText.trim(); count[t] = (count[t] || 0) + 1; }
  const out = [];
  for (const a of all) {
    const t = a.innerText.trim(), rs = a.getClientRects();
    if (t.length < 3 || t.length > 32 || count[t] > 1 || rs.length !== 1) continue;
    const r = rs[0];
    if (r.width < 10 || r.height < 10 || r.top < 0 || r.bottom > innerHeight || r.left < 0 || r.right > innerWidth) continue;
    const el = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
    if (!el || !(el === a || a.contains(el))) continue;
    out.push({text: t, box: [r.left, r.top, r.right, r.bottom]});
  }
  const k = Math.max(1, Math.floor(out.length / n));
  return out.filter((_, i) => i % k === 0).slice(0, n);
}"""


def norm(box: list[float]) -> list[int]:
    x0, y0, x1, y1 = box
    return [round(x0 / W * 1000), round((y0 + BAR) / H * 1000), round(x1 / W * 1000), round((y1 + BAR) / H * 1000)]


class Grabber:
    def __init__(self) -> None:
        self.frame: rtc.VideoFrame | None = None
        self.at = 0.0

    async def read(self, track: rtc.Track) -> None:
        async for ev in rtc.VideoStream(track):
            self.frame, self.at = ev.frame, time.time()

    async def settled(self, seconds: float = 2.0) -> bytes:
        # A frame received after the page has been still for a while, so the encoder has
        # refined it to the quality the agent normally sees.
        await asyncio.sleep(seconds)
        t = time.time()
        while self.at < t:
            await asyncio.sleep(0.05)
        return await asyncio.to_thread(jpeg, self.frame)


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    room_name = f"fast-grounding-{int(time.time())}"
    await private_room(room_name)
    pc = Computer(BrowserBackend(headless=True, start_url=FORM), room_name, EventLog(None))
    await pc.start(URL, with_mic=False)
    grab = Grabber()
    agent = rtc.Room()
    agent.on("track_subscribed", lambda track, pub, p: asyncio.create_task(grab.read(track))
             if track.kind == rtc.TrackKind.KIND_VIDEO else None)
    await agent.connect(URL, token("agent-grounding", room_name))
    page = pc.backend.page
    items: list[dict] = []

    async def shot(name: str) -> str:
        path = OUT / f"{name}.jpg"
        path.write_bytes(await grab.settled())
        return path.name

    async def do(*lines: str) -> None:
        for line in lines:
            cmd = parse_line(line)
            if cmd.x is not None:
                cmd.x, cmd.y = cmd.x / 1000 * W, cmd.y / 1000 * H
            await pc.backend.execute(cmd)
            await asyncio.sleep(0.3)

    async def box(sel: str) -> list[int]:
        return norm(await page.evaluate(BOX_JS, sel))

    def add(img: str, goal: str, expect: dict, history: list[str] | None = None) -> None:
        items.append({"id": f"{img[:-4]}-{len(items)}", "image": img, "goal": goal, "history": history or [],
                      "expect": expect})

    async def links(img: str, n: int) -> None:
        for link in await page.evaluate(LINKS_JS, n):
            add(img, f'Click the "{link["text"]}" link.', {"verb": "click", "box": norm(link["box"])})

    # The local form: single targets, then the steps of filling it in.
    img = await shot("form")
    for sel, what in [("#name", "the Full name field"), ("#email", "the Email field"), ("#track", "the Track dropdown"),
                      ("button[type=submit]", "the Submit registration button"), ("label:has(#dinner)", "the dinner checkbox")]:
        add(img, f"Click {what}.", {"verb": "click", "box": await box(sel)})
    goal = "Register Ada Lovelace, ada@example.com, track Training. Do not submit."
    add(img, goal, {"verb": "click", "box": await box("#name")})
    await do('click "Full name"', 'type "Ada Lovelace"')
    img = await shot("form-name")
    add(img, goal, {"verb": "click", "box": await box("#email")}, ['click on the Full name field', 'type "Ada Lovelace"'])
    await do('click "Email address"')
    img = await shot("form-email-focus")
    add(img, goal, {"verb": "type", "text": "ada@example.com"},
        ['click on the Full name field', 'type "Ada Lovelace"', 'click on the Email field'])
    await do('type "ada@example.com"', 'click "Training"')
    img = await shot("form-filled")
    add(img, goal, {"verb": "done"}, ['click on the Full name field', 'type "Ada Lovelace"', 'click on the Email field',
                                      'type "ada@example.com"', 'click "Training" in the Track dropdown'])

    # Wikipedia: the main page and an article.
    await page.goto("https://en.wikipedia.org/wiki/Main_Page", wait_until="load")
    img = await shot("wiki-main")
    add(img, "Click the search box.", {"verb": "click", "box": await box("input[name=search]")})
    add(img, "Search Wikipedia for WebRTC.", {"verb": "click", "box": await box("input[name=search]")})
    await links(img, 5)
    await page.click("input[name=search]")
    img = await shot("wiki-search-focus")
    add(img, "Search Wikipedia for WebRTC.", {"verb": "type", "text": "webrtc"}, ["click on the search box"])
    await page.keyboard.insert_text("WebRTC")
    img = await shot("wiki-search-typed")
    add(img, "Search Wikipedia for WebRTC.", {"verb": "press", "text": "enter"},
        ["click on the search box", 'type "WebRTC"'])
    await page.goto("https://en.wikipedia.org/wiki/WebRTC", wait_until="load")
    img = await shot("wiki-webrtc")
    add(img, "Click the search box.", {"verb": "click", "box": await box("input[name=search]")})
    await links(img, 6)
    add(img, "Open the Wikipedia article about WebRTC.", {"verb": "done"})

    # Google.
    await page.goto("https://www.google.com", wait_until="load")
    img = await shot("google")
    add(img, "Click the search box.", {"verb": "click", "box": await box("textarea[name=q], input[name=q]")})
    await links(img, 4)

    # The reaction page: a button somewhere, or nothing yet.
    await page.goto(page_url("still"), wait_until="load")
    goal = "Click the blue button every time it appears."
    add(await shot("react-empty"), goal, {"verb": "wait"})
    for k in range(3):
        await page.evaluate("() => place()")
        img = await shot(f"react-{k}")
        add(img, goal, {"verb": "click", "box": await box("#t")})

    (OUT / "items.jsonl").write_text("".join(json.dumps(i) + "\n" for i in items))
    print(f"{len(items)} items, {len({i['image'] for i in items})} screenshots → {OUT}")
    await agent.disconnect()
    await pc.close()


if __name__ == "__main__":
    asyncio.run(main())
