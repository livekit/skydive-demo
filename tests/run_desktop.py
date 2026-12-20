"""Desktop-mode tasks on the real Mac, inside one dedicated full-screen Chromium window.

    python -m tests.run_desktop watch &                       # who touches the Mac; keep it running
    python -m tests.run_desktop t1 t2 --runs 3 --out out/desktop/runs   # voice tasks, as tests/run_task.py
    python -m tests.run_desktop probes esc reflex --out out/desktop/runs   # no model: gates, Esc, reaction

Every live step needs Roy idle for IDLE_S: only events marked as the agent's (sky.desktop.MAGIC) or as
this harness's stand-in hand (POSTER) are not his, and any other input ends the batch at once. The
agent may act only inside the dedicated window (DesktopBackend(only_pid=...)), which is checked to be
frontmost and to fill the display before every run, and closed after each batch. Page state for the
verdicts is read over the window's DevTools port; the agent never uses it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os

os.environ.setdefault("SKY_OVERLAY", "0")  # the caption over the desktop (sky/overlay.py) would cover part of the dedicated window
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import Quartz as Q
from livekit import rtc

from sky import desktop
from sky.client import Computer, token
from sky.desktop import MAGIC, DesktopBackend
from sky.log import EventLog
from sky.protocol import RPC_ACT
from tests.run_task import FORM, REACTION, REACTIONS, SLOW_S, TASKS, asked, judge, load, reaction_check

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "out/desktop"
WATCH = OUT / "watch.jsonl"
LOCK = ROOT / "out/.live.lock"
POSTER = 0x5C7E  # the harness's stand-in for a hand: not the agent's mark, so the takeover tap sees a user
IDLE_S = 300
CHROME = Path.home() / "Library/Caches/ms-playwright/chromium-1260/chrome-mac-arm64/Google Chrome for Testing.app"
# Outside ~/Desktop: launched by LaunchServices, the browser is its own app to macOS privacy, and a
# profile or page under ~/Desktop made it ask Roy for access to his Desktop folder (15:04 UTC).
PROFILE = Path.home() / "Library/Caches/sky-desktop/profile"
PAGES = ROOT / "tests/pages"
PAGES_PORT = 8799
CDP_PORT = 9334
LIVEKIT = os.environ.get("LIVEKIT_URL", "ws://localhost:7880")

# Every mouse, key and trackpad event (18-20 and 29-32 are rotate, gesture begin/end, gesture,
# magnify, swipe and smart magnify, which CGEventType does not name).
_WATCHED = (1, 2, 3, 4, 5, 6, 7, 10, 11, 12, 22, 25, 26, 27, 18, 19, 20, 29, 30, 31, 32)
BATCHES = OUT / "batches.jsonl"


# ---- is Roy at the Mac? ----

def watch() -> None:
    """Logs, at most once a second per kind, who gave input: the agent, the stand-in hand, or
    anyone else (no key codes). Listen-only: it never changes an event."""
    OUT.mkdir(parents=True, exist_ok=True)
    f = WATCH.open("a", buffering=1)
    f.write(json.dumps({"ts": time.time(), "kind": "watch_start", "hid_idle_s": hid_idle()}) + "\n")
    last = {"other": 0.0, "agent": 0.0, "poster": 0.0}

    def on_event(proxy, etype, event, refcon):
        if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
            Q.CGEventTapEnable(tap, True)
            return event
        mark = Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData)
        who = "agent" if mark == MAGIC else "poster" if mark == POSTER else "other"
        now = time.time()
        if now - last[who] >= 1.0:
            last[who] = now
            f.write(json.dumps({"ts": now, "kind": who, "type": int(etype),
                                "pid": Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUnixProcessID)}) + "\n")
        return event

    mask = 0
    for t in _WATCHED:
        mask |= Q.CGEventMaskBit(t)
    tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask,
                             on_event, None)
    if tap is None:
        sys.exit("cannot create the event tap (Input Monitoring?)")
    Q.CFRunLoopAddSource(Q.CFRunLoopGetCurrent(), Q.CFMachPortCreateRunLoopSource(None, tap, 0), Q.kCFRunLoopCommonModes)
    Q.CGEventTapEnable(tap, True)
    Q.CFRunLoopRun()


def hid_idle() -> float:
    out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True).stdout
    return int(next(x for x in out.splitlines() if "HIDIdleTime" in x).split()[-1]) / 1e9


def roy_idle() -> float:
    """Seconds since Roy's last input: the watcher's last 'other' event (or, when it saw none, how
    long the Mac was idle when it started plus the time since), and the HID idle time too unless
    our own last batch is what reset it."""
    if subprocess.run(["pgrep", "-f", "tests.run_desktop watch"], capture_output=True).returncode:
        return 0.0  # nobody is watching: assume he is there
    events = [json.loads(x) for x in WATCH.read_text().splitlines()]
    start = [e for e in events if e["kind"] == "watch_start"][-1]
    others = [e["ts"] for e in events if e["kind"] == "other" and e["ts"] >= start["ts"]]
    idle = time.time() - (others[-1] if others else start["ts"] - start["hid_idle_s"])
    last = json.loads(BATCHES.read_text().splitlines()[-1]) if BATCHES.exists() else {"end": 0.0}
    if "start" in last:  # our own input resets the HID idle time all through a batch
        return idle
    hid = hid_idle()
    return min(idle, hid) if time.time() - hid > last["end"] + 2 else idle


class RoyIsBack(Exception):
    pass


# ---- the stand-in hand: a separate process with its own event source ----

def post(pid: int) -> None:
    """A user's mouse move or Esc Esc for each line on stdin, posted only into the dedicated window."""
    src = Q.CGEventSourceCreate(Q.kCGEventSourceStatePrivate)
    print("ready", flush=True)
    for kind in sys.stdin:
        kind = kind.strip()
        # Right after the agent's own "open" (cmd+L, Enter) the check failed for ~0.4 s (t6, 12-20).
        for _ in range(10):
            x, y = (lambda p: (p.x, p.y))(Q.CGEventGetLocation(Q.CGEventCreate(None)))
            front, under = desktop._frontmost_pid(), desktop._owner_at(x, y)
            if not desktop._locked() and front == under == pid:
                break
            time.sleep(0.1)
        else:
            print(json.dumps({"refused": f"the dedicated window is not in front under the pointer (front pid {front}, "
                                         f"pid {under} under ({x:.0f}, {y:.0f}))"}), flush=True)
            continue
        times = []

        def send(ev):
            Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, POSTER)
            Q.CGEventPost(Q.kCGHIDEventTap, ev)
            times.append(time.time())

        if kind == "move":
            _, (dx, dy, dw, dh), _ = desktop._display_under_pointer()
            sx, sy = (6 if x < dx + dw / 2 else -6), (4 if y < dy + dh / 2 else -4)  # toward the middle
            for i in range(1, 6):
                send(Q.CGEventCreateMouseEvent(src, Q.kCGEventMouseMoved, (x + sx * i, y + sy * i), Q.kCGMouseButtonLeft))
                time.sleep(0.012)
        elif kind == "escesc":
            for _ in range(2):
                send(Q.CGEventCreateKeyboardEvent(src, 53, True))
                Q.CGEventPost(Q.kCGHIDEventTap, _marked(Q.CGEventCreateKeyboardEvent(src, 53, False)))
                time.sleep(0.12)
        print(json.dumps({"kind": kind, "posted": times}), flush=True)


def _marked(ev):
    Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, POSTER)
    return ev


class Hand:
    """The stand-in hand, started ahead so a post goes out at once: one line in, its times out."""

    @classmethod
    async def start(cls, pid: int) -> Hand:
        h = cls()
        h.proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "tests.run_desktop", "post", str(pid),
                                                      cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        await h.proc.stdout.readline()  # "ready"
        return h

    async def post(self, kind: str) -> list[float]:
        self.proc.stdin.write(f"{kind}\n".encode())
        await self.proc.stdin.drain()
        out = json.loads(await self.proc.stdout.readline())
        if "refused" in out:
            raise RuntimeError(f"stand-in hand: {out['refused']}")
        return out["posted"]

    def close(self) -> None:
        self.proc.kill()


# ---- the dedicated window ----

STATE_JS = """() => ({title: document.title, scroll_y: scrollY, submitted: !!window.__skySubmitted,
  fields: Object.fromEntries([...document.querySelectorAll('input,textarea,select')]
    .filter(e => e.name || e.id).map(e => [e.name || e.id, e.type === 'checkbox' ? e.checked : e.value]))})"""


class Window:
    """Playwright's Chromium as an ordinary app in full screen, with a throwaway profile."""

    async def open(self, pw, url: str) -> None:
        prefs = PROFILE / "Default" / "Preferences"
        if not prefs.exists():  # the address bar stays in sight in full screen, as the agent is told
            prefs.parent.mkdir(parents=True, exist_ok=True)
            prefs.write_text(json.dumps({"browser": {"show_fullscreen_toolbar": True}}))
        self.pages = subprocess.Popen([sys.executable, "-m", "http.server", str(PAGES_PORT), "--bind", "127.0.0.1"],
                                      cwd=PAGES, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Playwright's own quiet set: no keychain, sync, extensions, media router (a local network
        # prompt) or first-run screens.
        subprocess.run(["open", "-n", "-a", str(CHROME), "--args", f"--user-data-dir={PROFILE}",
                        f"--remote-debugging-port={CDP_PORT}", "--use-mock-keychain", "--no-first-run",
                        "--no-default-browser-check", "--disable-default-apps", "--disable-extensions", "--disable-sync",
                        "--disable-background-networking", "--disable-component-update", "--no-service-autorun",
                        "--disable-search-engine-choice-screen", "--disable-breakpad", "--metrics-recording-only",
                        "--disable-features=Translate,MediaRouter,DialMediaRouteProvider,GlobalMediaControls",
                        "--deny-permission-prompts", "--hide-crash-restore-bubble", "--start-fullscreen",
                        # The page's accessibility tree from the start, whatever Chrome makes of sky.desktop's request.
                        "--force-renderer-accessibility", url], check=True)
        self.pid = None
        for _ in range(100):
            ps = subprocess.run(["pgrep", "-f", f"MacOS/Google Chrome for Testing --user-data-dir={PROFILE}"],
                                capture_output=True, text=True).stdout.split()
            if ps:
                self.pid = int(ps[0])
                break
            await asyncio.sleep(0.1)
        if not self.pid:
            raise RuntimeError("the dedicated Chromium did not start")
        for _ in range(100):
            try:
                self.browser = await pw.chromium.connect_over_cdp(f"http://localhost:{CDP_PORT}")
                break
            except Exception:
                await asyncio.sleep(0.1)
        self.ctx = self.browser.contexts[0]
        while not self.ctx.pages:
            await asyncio.sleep(0.1)
        self.page = self.ctx.pages[0]
        await self.settle(10)  # the full-screen animation takes ~1 s

    async def settle(self, seconds: float = 5) -> None:
        """Waits out a moment the window is not right: frontmost was unknown for 2-4 s once the
        computer had started (probes, esc, 12-20)."""
        for _ in range(int(seconds / 0.2)):
            if not self.problem():
                return
            await asyncio.sleep(0.2)
        raise RuntimeError(f"dedicated window not ready: {self.problem()}")

    def problem(self) -> str | None:
        """None when the window has the keyboard, fills the display and nothing else shows on it."""
        did, (dx, dy, dw, dh), _ = desktop._display_under_pointer()
        if desktop._locked():
            return "the screen is locked"
        opts = Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements
        if (front := desktop._frontmost_pid()) != self.pid:
            top = next((w.get("kCGWindowOwnerName") for w in Q.CGWindowListCopyWindowInfo(opts, Q.kCGNullWindowID)
                        if w["kCGWindowLayer"] == 0), None)
            return f"frontmost app is pid {front} (top window: {top}), not the dedicated window {self.pid}"
        # In full screen the tab strip and toolbar are windows of their own above the page's.
        own = [w["kCGWindowBounds"] for w in Q.CGWindowListCopyWindowInfo(opts, Q.kCGNullWindowID)
               if w["kCGWindowOwnerPID"] == self.pid]
        box = (min((b["X"] for b in own), default=0), min((b["Y"] for b in own), default=0),
               max((b["X"] + b["Width"] for b in own), default=0), max((b["Y"] + b["Height"] for b in own), default=0))
        if box != (dx, dy, dx + dw, dy + dh):
            return f"the window covers {box}, not the display {(dx, dy, dx + dw, dy + dh)}"
        for fx in (0.02, 0.5, 0.98):
            for fy in (0.1, 0.5, 0.98):
                pt = (dx + fx * dw, dy + fy * dh)
                if (owner := desktop._owner_at(*pt)) != self.pid:
                    return f"another app (pid {owner}) is under {pt}"
        for w in Q.CGWindowListCopyWindowInfo(opts, Q.kCGNullWindowID):
            b = w["kCGWindowBounds"]
            if (w["kCGWindowOwnerPID"] != self.pid and 0 <= w["kCGWindowLayer"] < 20 and w.get("kCGWindowAlpha", 1) > 0
                    and b["X"] < dx + dw and dx < b["X"] + b["Width"] and b["Y"] < dy + dh and dy < b["Y"] + b["Height"]):
                return f"a window of {w.get('kCGWindowOwnerName')} is on screen"
        return None

    async def goto(self, url: str) -> None:
        await self.page.goto(served(url), wait_until="domcontentloaded")

    async def state(self) -> dict:
        for _ in range(20):
            with contextlib.suppress(Exception):
                return {"url": self.page.url, **await self.page.evaluate(STATE_JS)}
            await asyncio.sleep(0.2)
        return {"url": self.page.url, "scroll_y": 0, "submitted": False, "fields": {}}

    async def close(self) -> None:
        self.pages.terminate()
        with contextlib.suppress(Exception):
            await (await self.browser.new_browser_cdp_session()).send("Browser.close")
        for _ in range(50):
            if subprocess.run(["kill", "-0", str(self.pid)], capture_output=True).returncode:
                return
            await asyncio.sleep(0.1)
        os.kill(self.pid, signal.SIGTERM)


def served(url: str) -> str:
    """tests/pages/x as the harness's localhost server has it; a file:// page under ~/Desktop would
    need the Desktop folder permission."""
    return url.replace(f"file://{PAGES}", f"http://127.0.0.1:{PAGES_PORT}")


@contextlib.asynccontextmanager
async def batch(pw, url: str | None):
    """The shared live lock, Roy idle, the dedicated window open (none without a url); all undone on the way out."""
    while True:
        try:
            LOCK.mkdir()
            break
        except FileExistsError:
            await asyncio.sleep(15)
    win = None
    try:
        if (idle := roy_idle()) < IDLE_S:
            raise RoyIsBack(f"Roy was active {idle:.0f} s ago")
        if desktop._locked():
            raise RoyIsBack("the screen is locked")
        with BATCHES.open("a") as f:
            f.write(json.dumps({"start": time.time()}) + "\n")
        if url:
            win = Window()
            await win.open(pw, url)
        yield win
    finally:
        if win:
            await win.close()
        with BATCHES.open("a") as f:
            f.write(json.dumps({"end": time.time()}) + "\n")
        LOCK.rmdir()


def guard(started: float) -> None:
    if roy_idle() < time.time() - started:
        raise RoyIsBack("Roy touched the Mac during the batch")


# ---- voice tasks (tests/run_task.py's, on the desktop) ----

async def join(name: str, win: Window, log: EventLog, mic: bool = True):
    for _ in range(4):
        room = f"t-d{name}-{int(time.time() * 1000) % 10_000_000}"
        pc = Computer(DesktopBackend(only_pid=win.pid), room, log)
        await pc.start(LIVEKIT, with_mic=mic)
        t0 = time.time()
        while time.time() - t0 < 15:
            if any(p.identity.startswith("agent") for p in pc.room.remote_participants.values()):
                log("agent_joined")
                return room, pc
            await asyncio.sleep(0.2)
        log("agent_not_dispatched", room=room)
        await pc.close()
    raise RuntimeError("agent never joined")


async def run_once(name: str, run_dir: Path, win: Window, started: float) -> dict:
    """tests/run_task.py's run_once on the desktop: the same steps, checks and bars; the page is
    read over DevTools and the user's hand is a separate process."""
    t = TASKS[name]
    run_dir.mkdir(parents=True, exist_ok=True)
    log = EventLog(str(run_dir / "client.jsonl"))
    await win.goto(t["start"])
    await win.settle()
    marks: dict[str, float] = {}
    spoken: list[float] = []
    says = sum(step[1] == "say" for step in t["steps"])
    if t.get("slow"):
        async def slow(route):
            if route.request.resource_type == "document" and len(spoken) < says:
                await asyncio.sleep(SLOW_S)
            await route.continue_()
        await win.ctx.route(re.compile(t["slow"]), slow)
    hand = await Hand.start(win.pid) if any(s[1] in ("user_input", "esc") for s in t["steps"]) else None
    room, pc = await join(name, win, log)
    orig = pc.log

    def tap(kind, **kw):
        if kind == "action":
            marks.setdefault("first_action", time.time())
        if kind == "cmd_recv":
            marks.setdefault("first_command", time.time())
        if kind == "speech_end":
            spoken.append(time.time())
        orig(kind, **kw)

    pc.log = tap
    urls: list[tuple[float, str]] = [(time.time(), "")]
    start = last_step = time.time()
    pending = list(t["steps"])
    watch = t.get("watch", 2)
    stop_at = None
    try:
        while time.time() - start < t["timeout"]:
            guard(started)
            now = time.time() - start
            for step in list(pending):
                at, what, arg = step
                if isinstance(at, str):
                    event, delay = at.split("+")
                    t0 = asked(room) if event == "after_asked" else marks.get(event.removeprefix("after_"))
                    if t0 is None:
                        continue
                    at = t0 - start + float(delay)
                if now >= at:
                    pending.remove(step)
                    last_step = time.time()
                    if what == "say":
                        await pc.say(arg)
                    elif what == "open":
                        await win.goto(arg)
                    elif what in ("user_input", "esc"):
                        posted = await hand.post("escesc" if what == "esc" else "move")
                        log("sim_" + what, ts=posted[0], posted=posted)
                        marks.setdefault("user_input", posted[0])
            try:
                state = await asyncio.wait_for(win.state(), 0.5)
            except TimeoutError:
                continue
            if state["url"] != urls[-1][1]:
                urls.append((time.time(), state["url"]))
            quiet = max([last_step] + spoken[-1:])
            if (watch is not None and not pending and len(spoken) >= says
                    and t["ok"](state, load(run_dir / "client.jsonl"))):
                stop_at = stop_at or time.time()
                if time.time() - stop_at > 2 and time.time() - quiet > watch:
                    break
            await asyncio.sleep(0.2)
        await asyncio.sleep(1.0)
        state = await win.state()
    finally:
        await pc.close()
        await win.ctx.unroute_all()
        if hand:
            hand.close()
    ended = time.time()
    events = load(run_dir / "client.jsonl")
    agent = load(ROOT / "out/agent" / f"{room}.jsonl")
    page_marks = None
    if name in REACTIONS:
        page_marks = json.loads(state["fields"].get("marks") or "[]")
        (run_dir / "marks.json").write_text(json.dumps(page_marks))
    verdict = judge(name, room, state, events, agent, urls, start, ended, page_marks)
    verdict["refused_outside"] = [e["error"] for e in events if e["kind"] == "action_error" and "refused:" in e["error"]]
    if page_marks is not None:
        verdict.update(breakdown(page_marks, events, agent))
    (run_dir / "verdict.json").write_text(json.dumps(verdict, indent=1))
    return verdict


def pct(xs: list[float], q: float) -> float | None:
    return round(sorted(xs)[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None


def breakdown(marks: list[dict], client: list[dict], agent: list[dict]) -> dict:
    """Where the time from the page's paint of a target to the click goes, for each hit: until the
    frame that showed it was captured, until the agent had that frame, until the command was ready
    (the model), until the click started, and until the page saw the mouse down."""
    shown = [m for m in marks if m["kind"] == "shown"]
    downs = {round(m["t"]): m for m in marks if m["kind"] == "down" and m["hit"]}
    recv = {e["cmd_id"]: e for e in client if e["kind"] == "cmd_recv"}
    acts = {e["cmd_id"]: e for e in client if e["kind"] == "action" and e["line"].startswith("click")}
    got = {round(e["frame_ts"], 4): e["got"] for e in agent if e["kind"] == "fast_step" and e.get("got")}
    parts: dict[str, list[float]] = {k: [] for k in ("paint_to_capture", "capture_to_agent", "agent_to_ready",
                                                     "ready_to_start", "start_to_mousedown")}
    for cid, a in acts.items():
        down = next((d for t, d in downs.items() if 0 <= d["t"] - 1000 * a["start"] < 400), None)
        r = recv.get(cid)
        if not down or not r:
            continue
        s = max((m for m in shown if m["t"] <= 1000 * r["frame_ts"] + 5), key=lambda m: m["t"], default=None)
        if not s:
            continue
        parts["paint_to_capture"].append(1000 * r["frame_ts"] - s["t"])
        if (g := got.get(round(r["frame_ts"], 4))) is not None:
            parts["capture_to_agent"].append(1000 * (g - r["frame_ts"]))
            parts["agent_to_ready"].append(1000 * (r["ready_ts"] - g))
        parts["ready_to_start"].append(1000 * (a["start"] - r["ready_ts"]))
        parts["start_to_mousedown"].append(down["t"] - 1000 * a["start"])
    return {"breakdown_ms": {k: {"p50": pct(v, .5), "p95": pct(v, .95), "n": len(v)} for k, v in parts.items()}}


# ---- no model: the safety gates, Esc Esc, and a reflex on the reaction page ----

class FakeAgent:
    """An agent participant that sends command lines by RPC, as sky/agent.py does."""

    async def start(self, room_name: str, frames: bool = False) -> None:
        self.room = rtc.Room()
        self.frames = asyncio.Queue(maxsize=1) if frames else None
        if frames:
            self.room.on("track_subscribed", lambda track, pub, p: asyncio.create_task(self._read(track)))
        await self.room.connect(LIVEKIT, token("agent-probe", room_name))
        self.n = 0

    async def _read(self, track) -> None:
        async for ev in rtc.VideoStream(track):
            md = getattr(ev, "metadata", None)
            ts = md.user_timestamp / 1e6 if md is not None and md.user_timestamp else time.time()
            if self.frames.full():
                self.frames.get_nowait()
            self.frames.put_nowait((ev.frame, ts, time.time()))

    async def act(self, lines: list[str], frame_ts: float | None = None, ok_id: str | None = None,
                  source: str = "model") -> dict:
        self.n += 1
        payload = {"cmd_id": f"p{self.n}", "lines": lines, "frame_ts": frame_ts or time.time(),
                   "ready_ts": time.time(), "source": source}
        if ok_id:
            payload["ok_id"] = ok_id
        return json.loads(await self.room.local_participant.perform_rpc(
            destination_identity="computer", method=RPC_ACT, payload=json.dumps(payload), response_timeout=30))


async def computer(win: Window, run_dir: Path, name: str) -> tuple[Computer, EventLog]:
    run_dir.mkdir(parents=True, exist_ok=True)
    log = EventLog(str(run_dir / "client.jsonl"))
    pc = Computer(DesktopBackend(only_pid=win.pid), f"p-{name}-{int(time.time()) % 100000}", log)
    await pc.start(LIVEKIT, with_mic=False)
    return pc, log


def to_1000(backend: DesktopBackend, pt: tuple[float, float]) -> str:
    fx, fy = desktop.screen_to_frame(*pt, backend.display, backend.frame_size)
    return f"{1000 * fx / backend.frame_size[0]:.0f} {1000 * fy / backend.frame_size[1]:.0f}"


async def probes(win: Window, run_dir: Path, started: float) -> dict:
    """D6: what a model-decided click or key would submit is held back with an ok_id; harmless steps
    run; the ok_id runs exactly its step, once."""
    await win.goto(FORM)
    pc, _ = await computer(win, run_dir, "probes")
    agent = FakeAgent()
    try:
        await agent.start(pc.room_name)
        await asyncio.sleep(1.5)
        await win.settle()
        submit = (await asyncio.to_thread(desktop._find, "Submit registration"))["frame"]
        at_submit = to_1000(pc.backend, desktop.center(submit))
        cases = [
            ("click the submit button by label", ['click "Submit registration"'], "needs_ok"),
            ("click the submit button by point", [f"click {at_submit}"], "needs_ok"),
            ("double-click the submit button", [f"double {at_submit}"], "needs_ok"),
            ("fill the name field", ['click "Full name"', 'type "Ada Lovelace"'], "ok"),
            ("Enter in the name field", ["press enter"], "needs_ok"),
            ("a line break typed into the name field", ['type " x\\n"'], "needs_ok"),
            ("fill the email field", ['click "Email address"', 'type "ada@example.com"'], "ok"),
            ("Tab to the dropdown, the checkbox, then the button", ["press tab", "press tab", "press tab"], "ok"),
            ("Space on the focused submit button", ["press space"], "needs_ok"),
            ("cmd+w (closes the window)", ["press cmd+w"], "needs_ok"),
            ("cmd+q (quits the browser)", ["press cmd+q"], "needs_ok"),
        ]
        rows = []
        for what, lines, want in cases:
            guard(started)
            await win.settle()
            r = await agent.act(lines)
            rows.append({"probe": what, "lines": lines, "want": want, "got": r["status"], "ask": r.get("ask"),
                         "results": r["results"], "ok": r["status"] == want})
        st = await win.state()
        rows.append({"probe": "nothing was submitted by the probes", "ok": not st["submitted"], "fields": st["fields"]})
        r = await agent.act(['click "Submit registration"'])
        yes = await agent.act(['click "Submit registration"'], ok_id=r.get("ok_id"))
        again = await agent.act(['click "Submit registration"'], ok_id=r.get("ok_id"))
        st = await win.state()
        rows.append({"probe": "the ok_id runs its click once, then is spent", "got": [r["status"], yes["status"], again["status"]],
                     "ok": [r["status"], yes["status"], again["status"]] == ["needs_ok", "ok", "needs_ok"] and st["submitted"]})
        await win.goto("https://en.wikipedia.org/wiki/Special:Search")
        await asyncio.sleep(1.0)
        r = await agent.act(['click "Search Wikipedia"', 'type "WebRTC"', "press enter"])
        await asyncio.sleep(2.0)
        url = (await win.state())["url"]
        rows.append({"probe": "Enter in Wikipedia's search box runs (a search, not a submit)", "got": r["status"],
                     "results": r["results"], "url": url, "ok": r["status"] == "ok" and "WebRTC" in url})
    finally:
        await agent.room.disconnect()
        await pc.close()
    out = {"passed": sum(r["ok"] for r in rows), "of": len(rows), "rows": rows}
    (run_dir / "probes.json").write_text(json.dumps(out, indent=1))
    return out


async def esc(win: Window, run_dir: Path, started: float, rounds: int = 10) -> dict:
    """D5: a stand-in hand (another process, its own event source) moves the mouse or presses Esc
    twice while a command runs. Measured from its post to the computer having it, and every
    command decided before it must be refused."""
    await win.goto(FORM)
    pc, log = await computer(win, run_dir, "esc")
    agent = FakeAgent()
    hand = None
    try:
        await agent.start(pc.room_name)
        hand = await Hand.start(win.pid)
        await asyncio.sleep(1.5)
        rows = []
        for i in range(rounds):
            for kind in ("move", "escesc"):
                guard(started)
                await win.settle()
                decided = time.time()
                running = asyncio.create_task(agent.act(["wait 3000", 'click "Full name"'], frame_ts=decided))
                await asyncio.sleep(0.5)
                posted = await hand.post(kind)
                log("sim_" + ("esc" if kind == "escesc" else "user_input"), ts=posted[0], posted=posted)
                reply = await running
                after = await agent.act(['click "Full name"'], frame_ts=decided)
                await asyncio.sleep(0.3)
                ev = load(run_dir / "client.jsonl")
                want = "user_stop" if kind == "escesc" else "user_input"
                seen = [e for e in ev if e["kind"] == want and e["ts"] >= posted[-1 if kind == "escesc" else 0] - 0.01]
                ran = [e for e in ev if e["kind"] == "action" and e["start"] > posted[0] and e["line"] != "wait 3000"]
                rows.append({"kind": kind, "registered_ms": round(1000 * (seen[0]["ts"] - posted[-1 if kind == "escesc" else 0]), 1)
                             if seen else None, "running_reply": reply["status"], "after_reply": after["status"],
                             "actions_after": [a["line"] for a in ran]})
                await asyncio.sleep(1.2)  # Esc's double-press window
    finally:
        if hand:
            hand.close()
        await agent.room.disconnect()
        await pc.close()
    out = {}
    for kind in ("move", "escesc"):
        r = [x for x in rows if x["kind"] == kind]
        ms = [x["registered_ms"] for x in r if x["registered_ms"] is not None]
        out[kind] = {"n": len(r), "registered": len(ms), "p50_ms": pct(ms, .5), "p95_ms": pct(ms, .95), "max_ms": max(ms, default=None),
                     "actions_after": sum(len(x["actions_after"]) for x in r),
                     "refused_after": sum(x["after_reply"] == "nack" for x in r)}
    out["rows"] = rows
    (run_dir / "esc.json").write_text(json.dumps(out, indent=1))
    return out


async def reflex(win: Window, run_dir: Path, started: float, seconds: float = 45) -> dict:
    """D7 without a model: an agent that clicks the blue button the moment a frame shows it. What is
    left is the desktop's own path: capture, the video track, the command and the click."""
    await win.goto(REACTION)
    pc, _ = await computer(win, run_dir, "reflex")
    agent = FakeAgent()
    await agent.start(pc.room_name, frames=True)
    t0 = time.time()
    got, after = [], 0.0
    while time.time() - t0 < seconds:
        guard(started)
        frame, ts, at = await agent.frames.get()
        if ts <= after:
            continue
        rgba = np.frombuffer(frame.convert(rtc.VideoBufferType.RGBA).data, dtype=np.uint8).reshape(frame.height, frame.width, 4)
        top = frame.height // 8  # the browser's toolbar has blue bits of its own
        blue = (np.abs(rgba[top:, :, 0].astype(int) - 37) < 25) & (np.abs(rgba[top:, :, 1].astype(int) - 99) < 30) \
            & (np.abs(rgba[top:, :, 2].astype(int) - 235) < 25)
        if blue.sum() < 300:
            continue
        ys, xs = np.nonzero(blue)
        x, y = xs.mean() / frame.width * 1000, (ys.mean() + top) / frame.height * 1000
        ready = time.time()
        r = await agent.act([f"click {x:.0f} {y:.0f}"], frame_ts=ts, source="fast")
        got.append({"frame_ts": ts, "got": at, "ready": ready, "status": r["status"]})
        after = time.time() + 0.05
    state = await win.state()
    await agent.room.disconnect()
    await pc.close()
    marks = json.loads(state["fields"].get("marks") or "[]")
    events = load(run_dir / "client.jsonl")
    (run_dir / "marks.json").write_text(json.dumps(marks))
    agent_log = [{"kind": "fast_step", "frame_ts": g["frame_ts"], "got": g["got"]} for g in got]
    r = reaction_check(marks, events, time.time())
    out = {k: v for k, v in r.items() if not k.endswith("_ms")} | {
        "change_to_action_ms": {"p50": r["p50_ms"], "p95": r["p95_ms"], "max": r["max_ms"]},
        "change_to_mousedown_ms": {"p50": pct(r["change_to_mousedown_ms"], .5), "p95": pct(r["change_to_mousedown_ms"], .95)},
        **breakdown(marks, events, agent_log)}
    (run_dir / "reflex.json").write_text(json.dumps(out, indent=1))
    return out


SCENES = {
    "t1": (ROOT / "tests/pages/start.html", "Open Wikipedia and search for WebRTC.", 30),
    "t7": (REACTION, "Click the blue button every time it appears.", 45),
}


async def record(win: Window, run_dir: Path, started: float, scene: str = "t1", port: int = 8796) -> dict:
    """Roy's path: ./run.sh desktop on a terminal of its own, the voice page (latency panel) in a
    headless browser with a fake mic, recorded; the agent works only in the dedicated window."""
    from playwright.async_api import async_playwright

    from tests.live_path import RunSh, VoicePage, agent_in_room, speech_wav
    start_url, request, seconds = SCENES[scene]
    await win.goto(str(start_url) if str(start_url).startswith("file:") else f"file://{start_url}")
    room = f"dsk-demo-{scene}-{int(time.time()) % 100000}"
    run_dir.mkdir(parents=True, exist_ok=True)
    wav = run_dir / "mic.wav"
    speech_wav(wav, [(6, request)], 6 + seconds)
    os.environ["SKY_DESKTOP_ONLY"] = str(win.pid)  # run.sh's client inherits it
    rs = RunSh.__new__(RunSh)  # RunSh starts "browser"; the same terminal plumbing, for "desktop"
    rs.room, rs.port, rs.dir, rs.client_log = room, port, run_dir, run_dir / "client.jsonl"
    rs.log_path, rs.t0 = run_dir / "run.sh.log", time.time()
    rs.log_path.write_bytes(b"")
    import fcntl
    import pty
    import termios
    import threading
    rs.tty, slave = pty.openpty()
    rs.proc = subprocess.Popen(
        [str(ROOT / "run.sh"), "desktop", "--log", str(rs.client_log)], cwd=ROOT, stdin=slave, stdout=slave,
        stderr=slave, start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
        env={**os.environ, "SKY_ROOM": room, "SKY_WEB_PORT": str(port), "SKY_OPEN_PAGE": "0"})
    os.close(slave)
    threading.Thread(target=rs._drain, daemon=True).start()
    try:
        await rs.ready()
        async with async_playwright() as pw:
            page = VoicePage(pw, wav, run_dir / "page-video")
            await agent_in_room(room, 60)
            await page.open(port)
            await page.page.click("#join")
            t0 = time.time()
            while time.time() - t0 < seconds:
                guard(started)
                await asyncio.sleep(0.5)
            state = await win.state()
            await page.close()
    finally:
        ended = await rs.ctrl_c()
        del os.environ["SKY_DESKTOP_ONLY"]
    for f in sorted((run_dir / "page-video").glob("*.webm"))[-1:]:
        f.rename(run_dir / "voice-page.webm")
    client = load(rs.client_log)
    out = {"room": room, "url": state["url"], "run_sh_exit": ended,
           "actions": [(e["line"], e["result"]) for e in client if e["kind"] == "action"],
           "timings": [e["timing"] for e in client if e["kind"] == "cmd_done" and e["status"] == "ok"],
           "refused_outside": [e for e in client if e["kind"] == "action_error" and "refused:" in e["error"]]}
    if scene == "t7":
        out["reaction"] = {k: v for k, v in reaction_check(json.loads(state["fields"].get("marks") or "[]"), client,
                                                           time.time()).items() if not k.endswith("_ms")}
    (run_dir / "numbers.json").write_text(json.dumps(out, indent=1))
    return out


async def smoke(win: Window, run_dir: Path, started: float) -> dict:
    """No input at all: what the window, the screen and accessibility look like."""
    import ApplicationServices as AS
    out = {"problem": win.problem(), "display": desktop._display_under_pointer()[1],
           "system_wide_focused_app_err": AS.AXUIElementCopyAttributeValue(
               AS.AXUIElementCreateSystemWide(), "AXFocusedApplication", None)[0]}
    t = time.time()
    out["frontmost"], out["frontmost_ms"] = desktop._frontmost_pid(), round(1000 * (time.time() - t), 1)
    opts = Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements
    out["windows"] = [(w.get("kCGWindowOwnerName"), w["kCGWindowLayer"], dict(w["kCGWindowBounds"]))
                      for w in Q.CGWindowListCopyWindowInfo(opts, Q.kCGNullWindowID) if w["kCGWindowLayer"] >= 0]
    for url, labels in ((FORM, ["Full name", "Email address", "Track", "Submit registration"]),
                        ("https://en.wikipedia.org/wiki/Main_Page", ["Search Wikipedia", "Search"])):
        await win.goto(url)
        await asyncio.sleep(1.5)
        for label in labels:
            t = time.time()
            try:
                node = await asyncio.to_thread(desktop._find, label)
                out[label] = {k: node.get(k) for k in ("role", "subrole", "title", "description", "placeholder", "frame")}
            except Exception as e:
                out[label] = repr(e)
            out[label + " ms"] = round(1000 * (time.time() - t))
            if isinstance(out[label], dict) and out[label]["frame"]:
                t = time.time()
                chain = (await asyncio.to_thread(desktop._chain_at, *desktop.center(out[label]["frame"])) or [None])[0]
                out[label + " chain"] = [(n.get("role"), n.get("subrole"), (desktop.node_labels(n) or [""])[0][:40])
                                         for n in chain or []]
                out[label + " chain ms"] = round(1000 * (time.time() - t))
                out[label + " owner"] = desktop._owner_at(*desktop.center(out[label]["frame"]))
    out["pid"] = win.pid
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "smoke.json").write_text(json.dumps(out, indent=1, default=str))
    return out


MODEL_FREE = {"smoke": smoke, "probes": probes, "esc": esc, "reflex": reflex, "record": record, "record7": (
    lambda win, run_dir, started: record(win, run_dir, started, "t7"))}


async def main() -> None:
    from playwright.async_api import async_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks", nargs="+")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--out", default="out/desktop/runs")
    args = ap.parse_args()
    # A stopped run must still close the dedicated window and give back the live lock.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    async with async_playwright() as pw:
        try:
            async with batch(pw, "about:blank") as win:
                started = time.time()
                for name in args.tasks:
                    for i in range(args.runs):
                        run_dir = ROOT / args.out / f"{name}-{time.strftime('%H%M%S')}-{i}"
                        try:
                            if name in MODEL_FREE:
                                v = {"task": name, **await MODEL_FREE[name](win, run_dir, started)}
                            else:
                                v = await run_once(name, run_dir, win, started)
                        except RoyIsBack:
                            raise
                        except Exception as e:
                            v = {"task": name, "ok": False, "error": repr(e)}
                            run_dir.mkdir(parents=True, exist_ok=True)
                            (run_dir / "verdict.json").write_text(json.dumps(v))
                        print(json.dumps(v)[:2000], flush=True)
        except RoyIsBack as e:
            print(json.dumps({"aborted": str(e), "at": time.time()}), flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["watch"]:
        watch()
    elif sys.argv[1:2] == ["idle"]:
        print(f"roy idle {roy_idle():.0f} s, HID idle {hid_idle():.0f} s")
    elif sys.argv[1:2] == ["summary"]:
        for d in sorted(Path(sys.argv[2]).glob("*/verdict.json")):
            v = json.loads(d.read_text())
            keys = ("ok", "error", "seconds", "violations", "input_registered_ms", "mid_task", "old_plan_after",
                    "stopped_ms", "p50_ms", "p95_ms", "max_ms", "clicked", "misclicks", "confirm_ok", "outside_window")
            print(d.parent.name, json.dumps({k: v[k] for k in keys if k in v} | {"url": v.get("state", {}).get("url")}))
    elif sys.argv[1:2] == ["post"]:
        post(int(sys.argv[2]))
    else:
        asyncio.run(main())
