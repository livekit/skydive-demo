"""Browser backend: an isolated Chromium window the agent can see and drive.

Frames come from the CDP screencast, which only emits when the page repaints, so change
gating is free. A drawn address bar on top lets the model read the current URL.
"""

from __future__ import annotations

import asyncio
import base64
import io
import time

from PIL import Image, ImageDraw, ImageFont
from playwright.async_api import async_playwright

from .backend import RISKY_WORDS, Frame, NeedsOK, OnFrame, OnUserInput
from .protocol import Command

W, H = 1280, 800
BAR = 40

KEYS = {
    "enter": "Enter", "return": "Enter", "esc": "Escape", "escape": "Escape", "tab": "Tab",
    "space": "Space", "backspace": "Backspace", "delete": "Delete", "up": "ArrowUp",
    "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight", "home": "Home", "end": "End",
    "pageup": "PageUp", "pagedown": "PageDown", "cmd": "Meta", "command": "Meta", "meta": "Meta",
    "ctrl": "Control", "control": "Control", "alt": "Alt", "option": "Alt", "shift": "Shift",
}

# Reports real user input to Python. Our own CDP input is trusted too, so we announce each
# injected event first (__skyExp) and skip exactly those. Moves with zero movement are
# Chrome's synthetic hover updates after a scroll, not a person.
SPY_JS = """
(() => {
  if (window.__skySpy) return; window.__skySpy = true;
  const report = (k, e) => window.__skyUserInput && window.__skyUserInput(k, Date.now() / 1000, `${e.type} ${e.key || ''} ${e.clientX ?? ''},${e.clientY ?? ''}`);
  // Wheel events arrive after CDP returns, so several announcements may be live at once.
  const ours = e => (window.__skyExp || []).some(x => performance.now() <= x.until && (e.type === 'keydown'
    ? x.keys.includes(e.key)
    : !!x.pt && Math.abs(e.clientX - x.pt[0]) <= 3 && Math.abs(e.clientY - x.pt[1]) <= 3));
  let lastMove = 0, lastEsc = 0;
  addEventListener('mousemove', e => {
    if ((!e.movementX && !e.movementY) || ours(e)) return;
    const t = performance.now(); if (t - lastMove < 100) return; lastMove = t; report('input', e);
  }, {capture: true, passive: true});
  addEventListener('mousedown', e => { if (!ours(e)) report('input', e); }, true);
  addEventListener('wheel', e => { if (!ours(e)) report('input', e); }, {capture: true, passive: true});
  addEventListener('keydown', e => {
    if (ours(e)) return;
    if (e.key === 'Escape') { const t = performance.now(); if (t - lastEsc < 1000) { report('stop', e); return; } lastEsc = t; }
    report('input', e);
  }, true);
})();
"""

EXPECT_JS = """([pt, keys]) => { const now = performance.now();
  window.__skyExp = (window.__skyExp || []).filter(x => x.until > now).concat([{pt, keys, until: now + 800}]); }"""

# What clicking el (or pressing Enter on it) would set off, or null. Search forms are exempt:
# a search is the commonest Enter there is and changes nothing. A label counts only when short,
# so a link titled "Order of the Garter" is not taken for an order button.
RISK_FN = """
const riskOf = (el, enter) => {
  if (!el) return null;
  const form = el.closest('form');
  const search = !!form && (form.getAttribute('role') === 'search' || !!form.querySelector('input[type=search]')
                            || /search/i.test(form.id + ' ' + form.getAttribute('action')));
  const ctl = el.closest('button,input,a,[role=button],[role=link],[role=menuitem]') || el;
  if (form && !search && (enter ? ctl.tagName !== 'TEXTAREA' && !el.isContentEditable
      : (ctl.tagName === 'BUTTON' && ctl.type === 'submit') || (ctl.tagName === 'INPUT' && /^(submit|image)$/.test(ctl.type))))
    return 'submit a form';
  const label = (ctl.getAttribute('aria-label') || (ctl.tagName === 'INPUT'
    ? (/^(submit|button|image)$/.test(ctl.type) ? ctl.value : '') : ctl.innerText) || '').trim().replace(/\\s+/g, ' ');
  return label && label.split(' ').length <= 3 && new RegExp('""" + RISKY_WORDS.replace("\\", "\\\\") + """', 'i').test(label)
    ? `press "${label}"` : null;
};
"""

# Finds the visible element that best matches a spoken label, scrolls it into view and
# returns its box, in one round trip.
FIND_JS = """
(label) => {""" + RISK_FN + """
  const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const want = norm(label);
  const sel = 'a,button,input,textarea,select,summary,label,[role],[onclick],[contenteditable=true],[tabindex]';
  const textOf = el => {
    const parts = [el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.getAttribute('title'),
                   el.getAttribute('alt'), el.getAttribute('name'), el.id];
    if (el.labels) for (const l of el.labels) parts.push(l.innerText);
    if (el.tagName === 'INPUT' && ['submit', 'button'].includes(el.type)) parts.push(el.value);
    parts.push(el.innerText);
    return parts.filter(Boolean).map(norm);
  };
  const visible = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  let best = null, bestScore = 0; const seen = [];
  for (const el of document.querySelectorAll(sel)) {
    if (!visible(el)) continue;
    const texts = textOf(el); if (!texts.length) continue;
    seen.push(texts[0].slice(0, 40));
    let score = 0;
    for (const t of texts) {
      if (t === want) score = Math.max(score, 3);
      else if (t.startsWith(want)) score = Math.max(score, 2);
      else if (t.length < 200 && t.includes(want)) score = Math.max(score, 1);
    }
    if (!score) continue;
    if (/^(INPUT|TEXTAREA|SELECT|BUTTON|A)$/.test(el.tagName)) score += 0.5;
    const r = el.getBoundingClientRect();
    if (r.top >= 0 && r.bottom <= innerHeight) score += 0.25;
    if (score > bestScore) { best = el; bestScore = score; }
  }
  // Native <select> popups never appear in the screencast, so options are picked by name.
  let opt = null;
  for (const sel of document.querySelectorAll('select')) {
    if (!visible(sel)) continue;
    for (const o of sel.options) {
      if (!o.value) continue;  // the "Choose a track" placeholder is not a choice
      const t = norm(o.text), score = t === want ? 3.6 : (t.includes(want) && want.length > 2 ? 1.6 : 0);
      if (score > bestScore) { bestScore = score; opt = [sel, o]; best = null; }
    }
  }
  if (opt) {
    const [sel, o] = opt; sel.value = o.value;
    sel.dispatchEvent(new Event('input', {bubbles: true})); sel.dispatchEvent(new Event('change', {bubbles: true}));
    return {found: true, selected: true, desc: `${o.text} in ${sel.name || sel.id || 'select'}`};
  }
  if (!best) return {found: false, seen: [...new Set(seen)].slice(0, 15)};
  if (best.tagName === 'SELECT')  // its native popup is invisible to the model; list the choices instead
    return {found: true, dropdown: true, desc: textOf(best)[0] || 'select',
            options: [...best.options].filter(o => o.value).map(o => o.text)};
  best.scrollIntoView({block: 'nearest', inline: 'nearest'});
  const r = best.getBoundingClientRect();
  return {found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, tag: best.tagName.toLowerCase(),
          desc: (textOf(best)[0] || '').slice(0, 60), risk: riskOf(best, false)};
}
"""

# A ring where the agent acts, so both the person watching and the model see it. Returns what
# a click there would set off (the ring has pointer-events: none, so it is not what is hit).
CURSOR_JS = """
([x, y]) => {""" + RISK_FN + """
  let c = document.getElementById('__skyCursor');
  if (!c) { c = document.createElement('div'); c.id = '__skyCursor';
    c.style.cssText = 'position:fixed;width:28px;height:28px;margin:-14px 0 0 -14px;border:3px solid #ff4d2e;border-radius:50%;pointer-events:none;z-index:2147483647;transition:left .12s,top .12s,opacity .6s';
    document.documentElement.appendChild(c); }
  c.style.left = x + 'px'; c.style.top = y + 'px'; c.style.opacity = '1';
  clearTimeout(window.__skyCursorT); window.__skyCursorT = setTimeout(() => c.style.opacity = '0', 1500);
  const el = document.elementFromPoint(x, y);
  return el && el.tagName === 'IFRAME' ? 'iframe' : riskOf(el, false);
}
"""

# The same inside an iframe, where payment buttons often live. One more frame down is not looked
# into and counts as risky.
FRAME_RISK_JS = """([x, y]) => {""" + RISK_FN + """
  const el = document.elementFromPoint(x, y);
  return el && el.tagName === 'IFRAME' ? 'click inside a nested frame' : riskOf(el, false);
}"""

ENTER_RISK_JS = "() => {" + RISK_FN + " return riskOf(document.activeElement, true); }"

# Selects the focused field's text so typing replaces it, and says whether anything editable
# has focus (focus inside an iframe can't be seen from here, so it counts).
FOCUS_JS = """() => { const e = document.activeElement;
  if (e && /^(INPUT|TEXTAREA)$/.test(e.tagName)) e.select();
  return !!e && (e.isContentEditable || /^(TEXTAREA|IFRAME)$/.test(e.tagName) || (e.tagName === 'INPUT'
    && !/^(checkbox|radio|button|submit|reset|image|file|range|color|hidden)$/.test(e.type))); }"""


def _font(size: int) -> ImageFont.ImageFont:
    for path in ("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


class BrowserBackend:
    def __init__(self, *, headless: bool, start_url: str, record_dir: str | None = None) -> None:
        self.headless = headless
        self.start_url = start_url
        self.record_dir = record_dir
        self._font = _font(18)
        self._last_page: Image.Image | None = None
        self._last_emit = 0.0
        self._tasks: list[asyncio.Task] = []
        self._nav_at = self._ready_at = 0.0  # main frame: last navigation asked for or committed, last page ready
        self.shown_at = 0.0  # frames captured after this show the page the last command loaded
        self._ready = asyncio.Event()

    async def start(self, on_frame: OnFrame, on_user_input: OnUserInput) -> None:
        self._on_frame, self._on_user_input = on_frame, on_user_input
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=self.headless, args=[f"--window-size={W},{H + 90}"]
        )
        ctx_args = {"viewport": {"width": W, "height": H}, "device_scale_factor": 1}
        if self.record_dir:
            ctx_args["record_video_dir"] = self.record_dir
            ctx_args["record_video_size"] = {"width": W, "height": H}
        self._ctx = await self._browser.new_context(**ctx_args)
        await self._ctx.expose_binding("__skyUserInput", self._dom_input)
        await self._ctx.add_init_script(SPY_JS)
        self.page = await self._ctx.new_page()
        self._ctx.on("page", self._on_new_page)
        self._cdp = await self._ctx.new_cdp_session(self.page)
        self._cdp.on("Page.screencastFrame", self._on_screencast)
        await self._cdp.send("Page.enable")
        main = (await self._cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]

        def on_nav(ev: dict, ready: bool) -> None:
            if (ev.get("frameId") or ev["frame"]["id"]) == main and ev.get("disposition", "currentTab") == "currentTab":
                self._nav_at = time.time()
                if ready:
                    on_ready(ev)

        def on_ready(_ev: dict) -> None:
            self._ready_at = time.time()
            self._ready.set()

        self._cdp.on("Page.frameRequestedNavigation", lambda ev: on_nav(ev, False))
        # A new document is ready to show once parsed; one restored from the back-forward cache or
        # a move within the same document at once.
        self._cdp.on("Page.frameNavigated", lambda ev: on_nav(ev, ev.get("type") == "BackForwardCacheRestore"))
        self._cdp.on("Page.navigatedWithinDocument", lambda ev: on_nav(ev, True))
        self._cdp.on("Page.domContentEventFired", on_ready)
        await self._cdp.send(
            "Page.startScreencast", {"format": "jpeg", "quality": 75, "maxWidth": W, "maxHeight": H}
        )
        await self.page.goto(self.start_url, wait_until="domcontentloaded")
        self._tasks.append(asyncio.create_task(self._heartbeat()))

    async def _on_new_page(self, page) -> None:
        # Keep everything in one tab: the screencast only watches the first page.
        if page is self.page:
            return
        await page.wait_for_load_state("commit")
        url = page.url
        await page.close()
        if url and url != "about:blank":
            await self.page.goto(url, wait_until="commit")

    def _on_screencast(self, ev: dict) -> None:
        asyncio.create_task(self._ack(ev["sessionId"]))
        self._set_page(ev["data"])
        asyncio.create_task(self._emit())

    def _set_page(self, jpeg_b64: str) -> None:
        img = Image.open(io.BytesIO(base64.b64decode(jpeg_b64))).convert("RGB")
        if img.size != (W, H):
            img = img.resize((W, H))
        self._last_page = img

    async def _ack(self, session_id: int) -> None:
        try:
            await self._cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:
            pass  # browser closing

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            if self._last_page is not None and time.time() - self._last_emit >= 1.0:
                await self._emit()

    async def _emit(self) -> None:
        self._last_emit = time.time()
        frame = Image.new("RGB", (W, H + BAR), (242, 243, 245))
        draw = ImageDraw.Draw(frame)
        draw.rounded_rectangle((60, 6, W - 20, BAR - 6), radius=14, fill=(255, 255, 255), outline=(210, 212, 216))
        draw.text((78, 10), self.page.url[:140], fill=(40, 40, 40), font=self._font)
        draw.text((18, 8), "◀ ▶", fill=(120, 120, 120), font=self._font)
        frame.paste(self._last_page, (0, BAR))
        await self._on_frame(Frame(frame, self._last_emit))

    async def _dom_input(self, _source, kind: str, ts: float, what: str = "") -> None:
        self.last_input_what = what
        await self._on_user_input("stop" if kind == "stop" else "input", ts)

    async def _expect(self, pt: tuple[float, float] | None = None, keys: list[str] | None = None) -> None:
        try:
            await self.page.evaluate(EXPECT_JS, [list(pt) if pt else None, keys or []])
        except Exception:
            pass  # page mid-navigation: no input events will reach it either

    async def _cursor(self, x: float, y: float, guard: bool) -> str | None:
        try:
            risk = await self.page.evaluate(CURSOR_JS, [x, y])
            if risk != "iframe":
                return risk
            for f in self.page.main_frame.child_frames:
                box = await (await f.frame_element()).bounding_box()
                if box and box["x"] <= x < box["x"] + box["width"] and box["y"] <= y < box["y"] + box["height"]:
                    return await f.evaluate(FRAME_RISK_JS, [x - box["x"], y - box["y"]])
            return None
        except Exception:
            if guard:  # page mid-navigation: what is under the point can't be told
                raise ValueError("the page is changing; look at the new screen first") from None
            return None

    async def execute(self, cmd: Command, guard: bool = False) -> str:
        since = time.time()
        result = await self._run(cmd, guard)
        if cmd.verb in ("click", "double", "press"):
            await asyncio.sleep(0.02)  # the navigation request of a link or Enter lands just after the input
        if cmd.verb in ("open", "back", "forward") or self._nav_at >= since:
            await self._new_page_painted(since)
        return result

    async def _new_page_painted(self, since: float, limit_s: float = 3.0) -> None:
        """A command that loads a page is done once the new page is parsed and on screen: until then
        the screen shows the old page or a blank one, and a model looking at it would act again.
        The picture is taken here, because the screencast's first frames after a navigation can
        still be blank, and sometimes it sends nothing for a second."""
        while self._ready_at < since:
            self._ready.clear()
            try:
                await asyncio.wait_for(self._ready.wait(), since + limit_s - time.time())
            except TimeoutError:
                return  # a slow page or a download: the model sees whatever is there
        self._set_page((await self._cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 75}))["data"])
        self.shown_at = time.time()
        await self._emit()

    async def _run(self, cmd: Command, guard: bool) -> str:
        p = self.page
        if cmd.verb in ("click", "double"):
            if cmd.x is not None:
                x, y, what = cmd.x, cmd.y - BAR, f"({cmd.x:.0f}, {cmd.y:.0f})"
                if y < 0:
                    raise ValueError("that point is on the address bar; use: open URL")
                risk = await self._cursor(x, y, guard)
            else:
                r = await p.evaluate(FIND_JS, cmd.target)
                if not r["found"]:
                    raise ValueError(f"nothing visible matches {cmd.target!r}; visible: {r['seen']}")
                if r.get("selected"):
                    return f"selected {r['desc']!r}"
                if r.get("dropdown"):
                    return (f"{r['desc']!r} is a dropdown with options {r['options']}; "
                            f"pick one with click \"<option>\" (do not press enter)")
                x, y, what, risk = r["x"], r["y"], f"{r['tag']} {r['desc']!r}", r["risk"]
                await self._cursor(x, y, False)
            if guard and risk:
                raise NeedsOK(risk)
            await self._expect((x, y))
            if cmd.verb == "double":
                await p.mouse.dblclick(x, y)
            else:
                await p.mouse.click(x, y)
            return f"{cmd.verb}ed {what}"
        if cmd.verb == "type":
            # Replace, not append: a query left in a search box after a stop became
            # "Raspberry PiOpus audio format".
            if not await p.evaluate(FOCUS_JS):
                raise ValueError("nothing editable has focus; click the field first")
            await p.keyboard.insert_text(cmd.text)
            return f"typed {cmd.text!r}"
        if cmd.verb == "press":
            keys = [KEYS.get(k.lower(), k if len(k) > 1 else k.lower()) for k in cmd.text.split("+")]
            chord = "+".join(keys)
            if guard and keys[-1] == "Enter" and (risk := await p.evaluate(ENTER_RISK_JS)):
                raise NeedsOK(risk)
            await self._expect(keys=keys + [k.upper() for k in keys if len(k) == 1] + [" "] * (keys[-1] == "Space"))
            await p.keyboard.press(chord)
            return f"pressed {chord}"
        if cmd.verb == "scroll":
            await self._expect((W / 2, H / 2))
            await p.mouse.move(W / 2, H / 2)
            await p.mouse.wheel(0, (1 if cmd.text == "down" else -1) * 500 * cmd.amount)
            return f"scrolled {cmd.text} {cmd.amount:g}"
        if cmd.verb == "open":
            try:
                await p.goto(cmd.target, wait_until="commit", timeout=15000)
            except asyncio.CancelledError:  # stopped by the user: the browser would keep loading
                await self._cdp.send("Page.stopLoading")
                raise
            return f"opened {cmd.target}"
        if cmd.verb == "back":
            await p.go_back(wait_until="commit", timeout=10000)
            return "went back"
        if cmd.verb == "forward":
            await p.go_forward(wait_until="commit", timeout=10000)
            return "went forward"
        if cmd.verb == "wait":
            await asyncio.sleep(cmd.amount / 1000)
            return f"waited {cmd.amount:g} ms"
        raise ValueError(f"unsupported {cmd.verb}")

    async def state(self) -> dict:
        info = await self.page.evaluate(
            """() => ({title: document.title, scroll_y: scrollY, submitted: !!window.__skySubmitted,
                 fields: Object.fromEntries([...document.querySelectorAll('input,textarea,select')]
                   .filter(e => e.name || e.id).map(e => [e.name || e.id, e.type === 'checkbox' ? e.checked : e.value]))})"""
        )
        return {"url": self.page.url, **info}

    async def simulate_user_input(self, kind: str = "input") -> None:
        """Test hook: a real-looking user event from outside any agent command."""
        if kind == "stop":
            await self.page.keyboard.press("Escape")
            await self.page.keyboard.press("Escape")
        else:
            await self.page.mouse.move(100, 300)
            await self.page.mouse.move(140, 330)

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        await self._ctx.close()
        await self._browser.close()
        await self._pw.stop()
