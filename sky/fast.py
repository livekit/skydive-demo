"""The fast executor: a vision model runs the see → act loop.

Gemini Live talks with the user and decides WHAT to do (a goal). This loop does it: on every
new frame from the computer it asks the model for one short command line and sends it at once,
until the model says done, the user takes over, or the goal is replaced.

The model runs on an OpenAI-compatible server (modal_fast/serve.py) or LiveKit Inference.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import shlex
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import aiohttp
import numpy as np

from .backend import described_risk
from .protocol import expand, parse_line

# What the computer answers a click by a name nothing on the screen bears (sky/browser.py, sky/desktop.py).
UNNAMED = re.compile(r"failed: (nothing visible matches|no element labeled)")
EARLY_CLICK = os.environ.get("SKY_EARLY_CLICK") == "1"

def _seen(path: Path) -> bool:
    """Whether a URL file was ever written here: once fast_up has run, a missing file means no GPU now."""
    return any(path.parent.glob("serve-*.log"))


def server_url(path: Path = Path(__file__).resolve().parents[1] / "out/fast/url") -> str | None:
    """The executor's model server, read as each session starts: scripts/fast_up.sh rewrites the file when
    the GPU comes up again, while SKY_FAST_URL keeps the URL the worker started with (12-20: a dead one,
    so every desktop run, T7 included, had no executor)."""
    try:
        return path.read_text().strip() or None
    except FileNotFoundError:  # a GPU stopped or still warming: no URL, not the worker's old one (12-21)
        return None if _seen(path) else os.environ.get("SKY_FAST_URL")


BROWSER_SCREEN = "The screenshot shows a browser window with its address bar at the top."
# Told it was a browser, on Roy's Mac it took Gmail's open new message for a page to start from (12-21).
DESKTOP_SCREEN = "The screenshot shows a Mac screen: work in its front window, and in the dialog open in it when there is one."
SYSTEM = f"""You operate a computer by looking at its screen. {BROWSER_SCREEN}
A red ring marks where you clicked last; it is not part of the page.
Reply with exactly one command and nothing else. The commands, with examples:
click "Sign in"      click the button, link, field or dropdown option showing this text or placeholder
click "Training"     picks the option "Training" in a dropdown, without opening it
click X Y            click the point X/1000 across and Y/1000 down the screenshot, for things without text
type "Ada" into "Name"   click the field showing this text or placeholder, then type
type "hello world"   type into the field that already has the cursor
press enter          also: press tab, press escape, press backspace
scroll down          also: scroll up
open wikipedia.org   go straight to a website
wait                 nothing to do on this screen yet; a loading spinner is never a target
done                 the goal is reached. Never submit or send anything the goal does not ask for.
Change only what the goal names: never tick, fill or pick anything else. Never submit a form while a text field or dropdown on it is still empty."""
# On a desktop a label is looked up through accessibility, which lags a page that changes fast (T7: none of
# the page's labels for its first 6 s, 4 targets missed) and costs ~20 ms more than a point: a repeating
# goal there clicks by points only.
POINTS = SYSTEM.replace("""click "Sign in"      click the button, link, field or dropdown option showing this text or placeholder
click "Training"     picks the option "Training" in a dropdown, without opening it
click X Y            click the point X/1000 across and Y/1000 down the screenshot, for things without text""",
                        "click X Y            click the point X/1000 across and Y/1000 down the screenshot, "
                        "at the middle of what to click")

# A one-off goal also gets the elements on the screen, each with an id: a click by id lands on the element's
# middle, where a click by point guesses at it, and a name it guessed can be one nothing bears.
MARKS = SYSTEM.replace("Reply with exactly one command and nothing else. The commands, with examples:\n",
                       "Under the screenshot is a list of the elements on it, one per line: #id, role, name (none for an icon), "
                       "and its middle X,Y; focused marks the one with the cursor. A line such as in dialog \"New Message\": "
                       "starts the elements inside that dialog.\nReply with exactly one command and nothing else. The commands, with examples:\n"
                        "click #12            click element 12 of the list: the best way to click anything listed\n"
                        "scroll down 1 #12    scroll over an element inside the requested pane\n"
                       'click #9 "trash can" an element with no name: say what it shows after its id\n'
                       'type "Ada" into #3   click field 3 of the list, then type\n')
READ = ("You name what is in the middle of a small piece of a computer screen: the button or icon there, in one to "
        "three words, for example: trash can, scissors, next month, bold; a button with words on it by its words. Where "
        "there is none, what is there, for example: blank area, rectangle, text.")
LOCATE = """You find one thing on a screenshot of a computer screen. Reply with exactly one line: click X Y at its middle, X/1000 across and Y/1000 down the screenshot, then in quotes what it is or does in one to three words, for example: click 512 88 "next month". If it is not on the screen, reply: none"""

SETTLE_S = 0.06
REPEATS = 3  # the same command with the same result this many times in a row is a loop, not progress
# A line that failed this many times since a command last ran is not sent again (play2048, 12-21: 'click "New Game"'
# 60 times in 40 s, each "no element labeled"). A one-off goal then ends as stuck, so Gemini plans again. A repeating
# goal's model sees no history and keeps asking for it: its next look waits for a change, as after a failure (T7: a
# target clicked once is asked for 1-2 times more once gone), and it ends as stuck when the model asked STUCK times.
FAILS = 2
STUCK = 5
FRAME_WAIT_S = 5.0  # the computer sends a frame at least once a second while it is connected
IDLE_S = 20.0  # a goal with nothing to do on screen for this long ends
# A frame is new to the model when a CELL x CELL cell's mean brightness moved by more than CHANGED
# (0-255) in a cell that had kept still for ANIM_S before the model's last look. In 16 px cells a
# 14 px link or a checkbox with its label moves its fullest cell by 26-59, a toast or the T7
# button by 150+, but text split across cells less: at 15, 1 in 10 T7s targets went unseen for a
# second. A turning spinner, the agent's fading cursor ring or a sweeping bar move theirs by
# 24-32, so size alone can't tell them apart: cells that keep moving are left out instead. Without
# that the executor called its model back to back on a page with a spinner (tests/bench_fast.py --task anim).
CELL = 16
CHANGED = 8
MOVED = 4  # a spinner turns a little between two frames, below CHANGED
ANIM_S = 1.0
# While a goal waits, a look at least this often at a small change the test above leaves out.
# Changes in cells that keep moving don't count: each look keeps the model busy ~160 ms, and a
# target that comes meanwhile waits for it (T7: a spinner turns 0.3-0.8 s before each button).
RECHECK_S = 0.5
# A repeating goal's own click: the cells it changes (the target going away, the cursor ring) are
# gathered from the frames of its first OWN_GATHER_S, and until the ring is gone (sky/browser.py:
# it holds 1.5 s, then fades over 0.6 s) a change there counts only above OWN_CHANGED: the ring
# moves its cells by 24-32, a new T7 button by 150. Left out all along, a new button in the same
# place went unseen (T7); left in, each look at them was a chance to click the ring as a new
# target. A click on them by coordinates is taken as wait until then. Only the cells within
# OWN_NEAR_PX (x, y) of where the click landed are its own, the ring and a typical button: a button
# that jumps when hit (S8b) is new somewhere else, and was refused as the click's own until it jumped again.
OWN_GATHER_S = 0.4
OWN_NEAR_PX = 64, 32
OWN_S = 2.3
OWN_CHANGED = 60
# A repeating goal's click decided on a frame older than this is not sent: on a still screen the newest
# frame can be 1 s old, and "Hello" from one was clicked just after its 1.2 s life ended (T7).
OLD_S = 0.6
SCALE = float(os.environ.get("SKY_FAST_SCALE", "1"))  # the model sees the screen at this size
_REF = re.compile(r'(click|double)\s+(?:on\s+)?(?:element\s+)?#(\d+)(?:\s+"([^"]+)")?', re.IGNORECASE)
_QUOTED = re.compile(r'(click|double|type)\s+(?:on\s+|at\s+)?(?:the\s+)?"([^"]+)"(.*)', re.IGNORECASE)
_INTO = re.compile(r'\s*(?:into|in)\s+(?:the\s+)?"?([^"]+?)"?(?:\s+(?:field|box|input))?[\s.]*$', re.IGNORECASE)
_OPEN = re.compile(r'open\s+"?((?:https?://)?[\w-]+(?:\.[\w-]+)+(?:/[^\s"]*)?)"?', re.IGNORECASE)
_WORDS = re.compile(r'(press)\s+"?([\w+]+)|(scroll)\s+(up|down)(?:\s+(\d+(?:\.\d+)?))?(?:\s+(#\d+))?', re.IGNORECASE)
_CLICK = re.compile(r"(click|double)[\s(:]*(?:at\s+)?\(?\s*(?:x\s*[=:]?\s*)?(\d+(?:\.\d+)?)[\s,]+(?:y\s*[=:]?\s*)?"
                    r"(\d+(?:\.\d+)?)", re.IGNORECASE)


@dataclass
class Step:
    line: str  # normalized command line, "" if the reply made no sense
    raw: str
    sent: float
    first: float | None
    done: float
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def ttft_ms(self) -> float:
        return 1000 * ((self.first or self.done) - self.sent)

    @property
    def total_ms(self) -> float:
        return 1000 * (self.done - self.sent)


def normalize(raw: str) -> str:
    """The model's reply as sky/protocol.py lines (one per line), or 'done' / 'wait'. Anything the
    model adds after the command is dropped; 'type "x" into "Field"' becomes a click and a type."""
    text = raw.strip().strip("`*").strip().replace("\u201c", '"').replace("\u201d", '"')
    line = text.splitlines()[0].strip() if text else ""
    if m := _REF.match(line):
        return f"{m.group(1).lower()} #{m.group(2)}" + (f' "{m.group(3)}"' if m.group(3) else "")
    if m := _CLICK.match(line):
        x, y = float(m.group(2)), float(m.group(3))
        if x <= 1 and y <= 1 and "." in m.group(2) + m.group(3):  # answered in 0-1
            x, y = x * 1000, y * 1000
        return f"{m.group(1).lower()} {x:.0f} {y:.0f}" if x <= 1000 and y <= 1000 else ""
    if m := _QUOTED.match(line):
        verb, text, rest = m.group(1).lower(), m.group(2), m.group(3)
        if verb != "type" or not re.match(r"\s*(into|in)\b", rest, re.IGNORECASE):
            return f'{verb} "{text}"'
        # A field that cannot be read back (cut off, say) must not turn into typing over whatever
        # field has the cursor.
        if not (f := _INTO.match(rest)):
            return ""
        field = f.group(1).strip()
        target = field if re.fullmatch(r"#\d+", field) else f'"{field}"'
        return f'click {target}\ntype "{text}"'
    if m := _OPEN.match(line):
        return f"open {m.group(1)}"
    if m := _WORDS.match(line):
        return " ".join(w for w in m.groups() if w).lower()
    verb = line.split(" ", 1)[0].lower().strip(".:!,*")
    return verb if verb in ("done", "wait") else ""


def says_what(line: str, goal: str, marks: str) -> str:
    """In a goal that deletes, sends or pays, a click by point, or by the id of an element listed with no
    name, that does not say what it hits says the goal: the computer cannot tell the trash icon from the
    bold one, and asks the user first (sky/backend.py described_risk)."""
    m = re.fullmatch(r"(click|double) (?:#(\d+)|\d+ \d+)", line)
    if not described_risk(goal) or not m or (m[2] and not re.search(rf"^#{m[2]} [^\"\n]*$", marks, re.M)):
        return line
    return f"{line} {shlex.quote(goal[:80])}"


def messages(jpeg: bytes, goal: str, history: list[str], system: str = SYSTEM, marks: str = "", context: str = "") -> list[dict]:
    done = "\n".join(f"- {h}" for h in history[-8:]) or "nothing yet"
    image = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": [
            {"type": "text", "text": f"{context}Goal: {goal}\nDone so far:\n{done}\nScreen:"},
            {"type": "image_url", "image_url": {"url": image}},
            {"type": "text", "text": (f"Elements on the screen:\n{marks}\n" if marks else "") + "Next command:"},
        ]},
    ]


async def step(http: aiohttp.ClientSession, url: str, jpeg: bytes, goal: str, history: list[str],
               model: str = "m", max_tokens: int = 20, system: str = SYSTEM, marks: str = "", context: str = "") -> Step:
    body = {
        "model": model, "messages": messages(jpeg, goal, history, system, marks, context), "max_tokens": max_tokens, "temperature": 0,
        "stop": ["\n"], "stream": True, "stream_options": {"include_usage": True},
        "chat_template_kwargs": {"enable_thinking": False},
    }
    sent, first, raw, usage = time.time(), None, "", {}
    async with http.post(f"{url}/v1/chat/completions", json=body) as r:
        if r.status != 200:
            raise RuntimeError(f"model server {r.status}: {(await r.text())[:300]}")
        async for chunk in r.content:
            if not chunk.startswith(b"data: ") or chunk.startswith(b"data: [DONE]"):
                continue
            d = json.loads(chunk[6:])
            if "error" in d:
                raise RuntimeError(f"model server: {d['error']}")
            if d.get("choices") and (delta := d["choices"][0].get("delta", {}).get("content")):
                first = first or time.time()
                raw += delta
            usage = d.get("usage") or usage
    return Step(normalize(raw), raw, sent, first, time.time(), usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0))


async def inference_step(client, jpeg: bytes, goal: str, history: list[str], max_tokens: int = 20,
                         system: str = SYSTEM, marks: str = "", context: str = "") -> Step:
    from livekit.agents import APIConnectOptions, APIStatusError, llm

    from .routes import keys, rotate, use_key

    instruction, user = messages(jpeg, goal, history, system, marks, context)
    ctx = llm.ChatContext()
    ctx.add_message(role="system", content=instruction["content"])
    # The SDK moves images before all text within a message. Keep the goal before the screenshot.
    before, image, after = user["content"]
    ctx.add_message(role="user", content=before["text"])
    ctx.add_message(role="user", content=[llm.ImageContent(image=image["image_url"]["url"]), after["text"]])
    sent, first, raw = time.time(), None, ""
    prompt = completion = 0
    tries = max(1, len(keys()))
    for attempt in range(tries):
        used = use_key(client)
        try:
            async with asyncio.timeout(10), client.chat(
                chat_ctx=ctx, conn_options=APIConnectOptions(timeout=10, max_retry=0),
                extra_kwargs={"temperature": 0, "stop": ["\n"], "max_tokens": max_tokens},
            ) as stream:
                async for chunk in stream:
                    if chunk.delta and chunk.delta.content:
                        first = first or time.time()
                        raw += chunk.delta.content
                    if chunk.usage:
                        prompt, completion = chunk.usage.prompt_tokens, chunk.usage.completion_tokens
            break
        except APIStatusError as e:
            if e.status_code != 429 or raw or attempt == tries - 1 or not rotate(used):
                raise
    # The SDK omits finish_reason. A capped reply or early EOF can look like a complete point.
    line = normalize(raw)
    if not 0 < completion < max_tokens or raw.count('"') % 2 or (system == LOCATE and not re.search(r'"[^"]+"', raw)):
        line = ""
    return Step(line, raw, sent, first, time.time(), prompt, completion)


async def read(http: aiohttp.ClientSession, url: str, jpeg: bytes, model: str = "m") -> str:
    """What the model names the button or icon in the middle of a crop of the screen."""
    body = {"model": model, "max_tokens": 8, "temperature": 0, "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": READ}, {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
                {"type": "text", "text": "What is it?"}]}]}
    async with http.post(f"{url}/v1/chat/completions", json=body) as r:
        r.raise_for_status()
        return (await r.json())["choices"][0]["message"]["content"].strip().strip('".')


def to_jpeg(frame, quality: int = 80) -> bytes:
    from livekit import rtc  # here, not at the top: the GPU container imports this module without livekit
    from PIL import Image

    rgba = frame.convert(rtc.VideoBufferType.RGBA)
    img = Image.frombuffer("RGBA", (rgba.width, rgba.height), bytes(rgba.data), "raw", "RGBA", 0, 1).convert("RGB")
    if SCALE != 1:
        img = img.resize((round(img.width * SCALE), round(img.height * SCALE)), Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


Send = Callable[[list[str], float], Awaitable[dict]]  # (lines, frame_ts) → computer.act reply


def thumb(frame) -> np.ndarray:
    """Mean brightness of each CELL x CELL cell of a frame."""
    from livekit import rtc

    f = frame if frame.type == rtc.VideoBufferType.I420 else frame.convert(rtc.VideoBufferType.I420)
    c = min(CELL, f.width, f.height)  # the stream's last frames can be tiny
    h, w = f.height // c * c, f.width // c * c
    y = np.frombuffer(f.data, np.uint8, count=f.width * f.height).reshape(f.height, f.width)[:h, :w]
    return y.reshape(h // c, c, w // c, c).mean((1, 3))


def _grow(cells: np.ndarray) -> np.ndarray:
    """The cells and their neighbours: the cursor ring's faint edge moves cells next to it a little."""
    out = cells.copy()
    out[1:] |= cells[:-1]
    out[:-1] |= cells[1:]
    out[:, 1:] |= out[:, :-1].copy()
    out[:, :-1] |= out[:, 1:].copy()
    return out


def _cell(x: float, y: float, shape: tuple[int, int]) -> tuple[int, int]:
    """The (row, column) of a 0-1000 point."""
    return min(int(y / 1000 * shape[0]), shape[0] - 1), min(int(x / 1000 * shape[1]), shape[1] - 1)


def _hits(line: str, cells) -> bool:
    """Whether a "click X Y" line lands on or next to one of these cells (a bool array over the screen)."""
    m = re.fullmatch(r"click (\d+) (\d+)", line)
    if not m or not isinstance(cells, np.ndarray):
        return False
    r, c = _cell(int(m[1]), int(m[2]), cells.shape)
    return bool(cells[max(r - 1, 0):r + 2, max(c - 1, 0):c + 2].any())


def _near(at: list[float] | None, shape: tuple[int, int]) -> np.ndarray:
    """The cells within OWN_NEAR_PX of where a click landed (0-1000); all of them for a command that clicked nowhere."""
    if not at:
        return np.ones(shape, bool)
    near = np.zeros(shape, bool)
    (r, c), dx, dy = _cell(*at, shape), *(px // CELL for px in OWN_NEAR_PX)
    near[max(r - dy, 0):r + dy + 1, max(c - dx, 0):c + dx + 1] = True
    return near


class FastExecutor:
    """Works on one goal at a time. Feed it every frame with offer(); run(goal) returns when the
    model says done, the computer refuses a command (the user took over), stop() is called or
    the budget of commands runs out. A repeating goal ("click it every time it appears") never
    ends with done, only with a stop or a new goal."""

    def __init__(self, url: str, send: Send, log: Callable[..., None] = lambda *a, **k: None,
                 model: str = "m", max_steps: int = 25, marks: Callable[[], Awaitable[str]] | None = None,
                 *, inference_model: str = "", once: bool = False) -> None:
        self.url, self.send, self.log, self.model, self.max_steps = url.rstrip("/"), send, log, model, max_steps
        self.once = once
        self.client = None
        if inference_model:
            from livekit.agents import inference

            self.client = inference.LLM(model=inference_model)
        self.marks = marks  # the computer's element list now, for each look of a one-off goal
        self._frame: tuple[object, float] | None = None
        self._new = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._settled = 0.0
        self._prev: np.ndarray | None = None  # thumb of the last frame looked at
        self._moved: np.ndarray | None = None  # per cell: capture time it last moved between two of them
        self._go = asyncio.Event()  # cleared while the user talks (pause)
        self._go.set()
        self.repeat = False
        self.points = False  # the computer is a desktop (sky/desktop.py)
        self.goal = ""
        self.context = ""  # what one screenshot cannot tell: the user's words, the steps taken just before this goal
        self.http: aiohttp.ClientSession | None = None

    def offer(self, frame, capture_ts: float) -> None:
        self._frame = (frame, capture_ts)
        self._new.set()

    async def warm(self) -> None:
        if self.client is not None:
            from PIL import Image

            buf = io.BytesIO()
            Image.new("RGB", (32, 32)).save(buf, format="JPEG")
            reply = await inference_step(self.client, buf.getvalue(), "Wait", [])
            if not reply.line:
                raise RuntimeError("Inference executor warm-up returned no complete step")
        else:
            await self.attach_holo(self.url)

    async def attach_holo(self, url: str) -> None:
        """Open two connections to the model server ahead of the first step: a repeating goal's look at a
        newer frame starts while the older one still streams."""
        if self.http is None:
            self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30),
                                              connector=aiohttp.TCPConnector(keepalive_timeout=60))
        url = url.rstrip("/")
        await asyncio.gather(self._health(url), self._health(url))
        self.url = url

    async def _health(self, url: str) -> None:
        async with self.http.get(f"{url}/health") as r:
            r.raise_for_status()  # a stopped GPU's tunnel still answers, with an error

    async def run(self, goal: str, max_steps: int | None = None, repeat: bool = False, context: str = "") -> str:
        self.stop()
        self._go.set()
        self.repeat, self.goal, self.context = repeat, goal, context
        self._task = asyncio.create_task(self._loop(max_steps or self.max_steps, repeat))
        try:
            return await self._task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            return "stopped: a new goal or the user interrupted"
        except Exception as e:  # noqa: BLE001 - the voice model's tool call must always get an answer
            return f"failed: {e!r}"

    @property
    def busy(self) -> bool:
        return bool(self._task) and not self._task.done()

    def stop(self) -> None:
        if self.busy:
            self._task.cancel()

    def pause(self) -> None:
        """No command goes out until resume() or a new goal; the model's next look waits too."""
        self._go.clear()

    def resume(self) -> None:
        self._go.set()

    def retarget(self, goal: str) -> None:
        """The running goal in new words, from its next look on: a restart would forget its own last click."""
        if goal != self.goal:
            self.goal = goal
            self.log("fast_goal", goal=goal)

    def _track(self, th: np.ndarray, ts: float) -> None:
        """Notes which cells moved since the last frame looked at."""
        if self._prev is None or th.shape != self._prev.shape:
            self._moved = np.zeros(th.shape)
        else:
            self._moved[np.abs(th - self._prev) > MOVED] = ts
        self._prev = th

    async def _next_frame(self, after: float, seen: dict | None, recheck: float,
                          probe=None) -> tuple[object, float, np.ndarray, bool]:
        """The newest frame captured after `after`; while the model waits (seen: the frame it
        answered "wait" to), only one that changed where the screen keeps still, or after
        `recheck` one with a small change there, or any one if seen was itself a fresh change. If seen
        is a frame the model skipped (the first after its click), with no newer one by `recheck` it is still the
        screen and gets the look: S8b's button, hit and up elsewhere at once, waited for the 1 s heartbeat.
        Returns (frame, capture time, thumb, changed)."""
        candidate = None
        while True:
            while not (self._frame and self._frame[1] > after):
                self._new.clear()
                try:
                    await asyncio.wait_for(self._new.wait(), recheck - time.time() if seen and seen.get("skipped") else None)
                except TimeoutError:
                    frame, ts = self._frame
                    return frame, ts, thumb(frame), False
            frame, ts = self._frame
            th = thumb(frame)
            if probe:
                before, point, finish = probe
                early = ts <= self._settled
                jump = False
                if early and th.shape == before.shape:
                    diff = np.abs(th - before)
                    near = _near(point, th.shape)
                    jump = bool(_grow(diff > MOVED).mean() <= 0.1 and (diff[~near] > CHANGED).any())
                    if jump and candidate is None:
                        candidate = th
                self.log("fast_capture", frame_ts=ts, offset_ms=round((ts - finish) * 1000, 2),
                         early=early, jump=jump, admitted=not early or EARLY_CLICK and jump,
                         matches_settled=(bool(np.all(np.abs(candidate - th) <= CHANGED))
                                          if not early and candidate is not None and candidate.shape == th.shape else None))
                if early and not (EARLY_CLICK and jump):
                    after = ts
                    continue
            self._track(th, ts)
            if seen is None:
                return frame, ts, th, False
            if th.shape != seen["th"].shape:  # the stream can change resolution under load: a new screen
                return frame, ts, th, True
            # Still at the look, or still since for ANIM_S (a spinner that stopped, with a button in its place).
            counts = seen["quiet"] | (self._moved < ts - ANIM_S)
            diff = np.abs(th - seen["th"])
            if (own := seen["own"]) and th.shape == own["cells"].shape and ts - own["t0"] < OWN_S:
                if ts - own["t0"] < OWN_GATHER_S:  # the first frame after the click can come before all of it shows
                    own["cells"] |= _grow(np.abs(th - own["ref"]) > MOVED) & own["near"]
                    own["after"] = th
                changed = bool((diff[own["cells"]] > OWN_CHANGED).any())
                counts &= ~own["cells"]
            else:
                changed = False
            diff = diff[counts]
            changed = changed or bool((diff > CHANGED).any())
            # The first frame of a new screen can reach the model half-encoded (it once said wait to a
            # blurred button and, the screen then still, waited 5 s): after a change, any newer frame.
            if changed or (ts > recheck and (seen["fresh"] or (diff > MOVED).any())):
                return frame, ts, th, changed
            after = ts

    async def _route(self, repeat: bool):
        if self.client is not None and not (repeat and self.once):
            return partial(inference_step, self.client)
        if not self.url:
            raise RuntimeError("Holo is unavailable")
        if self.http is None:
            await self.attach_holo(self.url)
        return partial(step, self.http, self.url, model=self.model)

    async def _loop(self, max_steps: int, repeat: bool) -> str:
        predict = await self._route(repeat)
        history: list[str] = []
        # seen: the frame the model last answered "wait" to: its thumb, its cells that had kept still for
        # ANIM_S, whether it was a fresh change, and the cells the last click changed (own)
        after, seen, recheck = self._settled, None, 0.0
        probe = None
        acted, own, decided_on, landed = time.time(), None, None, None
        newer = None  # a frame that showed a change while the model looked at an older one
        failed: dict[str, list] = {}  # since a command last ran: line -> [times sent and failed or asked for since, why]
        # A repeating goal's memory: its last steps and whether the screen changed after each, clicks without their
        # points (with them it clicked old targets' points again, T7s). With none, it pressed down hundreds of times on
        # a 2048 board that no longer moved (Roy, 12-21): the same screen got the same answer.
        recent, last = deque(maxlen=4), None
        while len(history) < max_steps:  # waiting on a loading page costs no step
            await self._go.wait()
            if time.time() - acted > IDLE_S:
                return f"stopped: nothing to do for {IDLE_S:.0f} s; done so far: " + ("; ".join(history) or "nothing")
            if dropped := newer is not None:
                (frame, ts, th, changed), newer = newer, None
            else:
                try:
                    frame, ts, th, changed = await asyncio.wait_for(self._next_frame(after, seen, recheck, probe), FRAME_WAIT_S)
                    probe = None
                except TimeoutError:
                    return f"stopped: no new screen frame for {FRAME_WAIT_S:.0f} s"
            got = time.time()
            if repeat and decided_on is not None and th.shape == decided_on.shape:  # the first frame after a click
                diff = np.abs(th - decided_on)
                cells, near = _grow(diff > MOVED), _near(landed, th.shape)
                key = last.startswith("press ")
                if key and not cells.any() and ts < self._settled:
                    after = ts
                    continue
                recent.append(f'{"a click" if last.startswith("click") else last} → '
                              + ("the screen changed" if cells.any() else "nothing changed"))
                last = None
                own = ({"cells": cells & near, "near": near, "t0": ts, "ref": decided_on, "after": th}  # after: the screen once it showed
                       if not key and cells.mean() <= 0.1 else None)
                # A jump outside the click's footprint is already the next target (S8b).
                if own and not (diff[~near] > CHANGED).any():
                    # What is new here is the click's own doing: asked about it, the model clicked its
                    # ring or a target already gone (T7s: 1 misclick in ~30 targets). This frame is what
                    # the next change is measured from; a missed target gets a look at the next frame, or at
                    # this one if none comes by recheck (_next_frame).
                    decided_on, seen, after = None, {"th": th, "quiet": self._moved < ts - ANIM_S, "fresh": True,
                                                     "own": own, "skipped": True}, ts
                    recheck = ts + 0.1
                    continue
            decided_on = None
            # A repeating goal gets no list: T7's targets come and go faster than it could be read.
            if self.marks and not repeat:
                jpeg, marks = await asyncio.gather(asyncio.to_thread(to_jpeg, frame), self.marks())
            else:
                jpeg, marks = await asyncio.to_thread(to_jpeg, frame), ""
            system = MARKS if marks else POINTS if repeat and self.points else SYSTEM
            look = asyncio.create_task(predict(
                jpeg, self.goal, list(recent) if repeat else history,
                system=system.replace(BROWSER_SCREEN, DESKTOP_SCREEN) if self.points else system,
                marks=marks, context=self.context))
            if repeat and not dropped:
                # A target that came while the model looked at an older frame waited for its answer, ~110 ms
                # (T7: the 300 ms runs). The look at a newer frame that shows a change starts at once; the
                # older one's answer is dropped. Not again for that look, so a busy screen can't starve it.
                watch = asyncio.create_task(self._next_frame(ts, {"th": th, "quiet": self._moved < ts - ANIM_S,
                                                                  "fresh": False, "own": own}, float("inf")))
                look.add_done_callback(lambda t: t.cancelled() or t.exception())
                try:
                    await asyncio.wait((look, watch), return_when=asyncio.FIRST_COMPLETED)
                finally:
                    watch.cancel()
                if not look.done():
                    newer = watch.result()
                    self.log("fast_dropped", frame_ts=ts, newer_ts=newer[1])
                    continue
            s = await look
            why = ("newer" if dropped else "new" if seen is None else "change" if changed
                   else "second" if seen["fresh"] else "recheck")
            self.log("fast_step", why=why, frame_ts=ts, got=got, jpeg_ready=s.sent, first=s.first, reply=s.done, line=s.line,
                     raw=s.raw, prompt_tokens=s.prompt_tokens, completion_tokens=s.completion_tokens, listed=len(marks.splitlines()),
                     jpeg_kb=round(len(jpeg) / 1024))
            after = ts
            if repeat and own and ts - own["t0"] < OWN_S and th.shape == own["after"].shape and _hits(
                    s.line, own["cells"] & ~_grow(np.abs(th - own["after"]) > OWN_CHANGED)):
                # It took the red ring of its own last click for a new target and clicked it again
                # and again (T7s: 53 misclicks in 30 targets). A new target there is a big change, and
                # is clicked (T7: refused one in the last one's place, missed).
                self.log("fast_own_mark", line=s.line)
                s.line = "wait"
            if repeat and s.line.startswith("click ") and (newest := self._frame)[1] > ts:
                # Still moving where it would click: a loading spinner, not a target (T7: clicked at its
                # centre, where the button came 0.3 s later). A target stays put once it is up.
                now = thumb(newest[0])
                if now.shape == th.shape and _hits(s.line, np.abs(now - th) > CHANGED):
                    self.log("fast_moving", line=s.line)
                    s.line = "wait"
            if repeat and s.line.startswith("click") and s.done - ts > OLD_S:
                self.log("fast_old", line=s.line, age_ms=round(1000 * (s.done - ts)))
                s.line, changed = "wait", True  # the next frame gets a look at once
            if s.line in ("", "wait") or (repeat and s.line == "done"):
                # After a fresh change, any newer frame gets a look from 0.1 s on (see _next_frame);
                # otherwise a small change gets one after RECHECK_S.
                seen = {"th": th, "quiet": self._moved < ts - ANIM_S, "fresh": changed, "own": own}
                recheck = ts + (0.1 if changed else RECHECK_S)
                continue
            if s.line == "done":
                return "done: " + ("; ".join(history) or "nothing was needed")
            if not self._go.is_set():
                continue  # decided while the user started talking: look again once they are heard
            s.line = "\n".join(says_what(line, self.goal, marks) for line in s.line.splitlines())
            if max_steps == 1 and ("\n" in s.line or s.line.startswith("type ")):
                return "stopped: needs more than a single interface action"
            if (f := failed.get(s.line)) and f[0] >= FAILS:
                f[0] += 1
                if not repeat or f[0] >= STUCK:
                    return (f"stuck: {s.line.replace(chr(10), '; ')} failed {FAILS} times ({f[1][:200]}); try another way; "
                            "done so far: " + ("; ".join(history) or "nothing"))
                self.log("fast_failed_before", line=s.line)
                seen = {"th": th, "quiet": self._moved < ts - ANIM_S, "fresh": False, "own": own}
                after, recheck = ts, ts + RECHECK_S
                continue
            ready = time.time()
            try:
                out = await self.send(s.line.splitlines(), ts)
                if not repeat:  # 12-20 baseline: "B", "Cut", "Delete" asked for three times, never found
                    out = await self.by_sight(s.line.splitlines(), out, self.send)
            except asyncio.CancelledError:
                # The command may still run on the computer; the next goal must not decide on a
                # frame from before it.
                self._settled = time.time() + 0.5
                raise
            if out["status"] == "held":  # cut off while the user talked, and they said no stop
                after, seen = time.time(), None
                continue
            if out["status"] == "nack":
                return "stopped: " + out["results"][-1]
            # The computer refuses a submit/send/buy/delete click (the 4B clicked "Submit registration" in
            # 3 of 4 runs whose goal said not to); the agent asks the user and runs it on their yes.
            if out["status"] == "needs_ok":
                return f"needs the user's OK: {out.get('ask')}; done so far: " + ("; ".join(history) or "nothing")
            if out["status"] == "error":
                failed[s.line] = [failed.get(s.line, [0])[0] + 1, out["results"][-1]]
            else:
                failed.clear()
            if repeat and out["status"] == "error" and len(out["results"]) == 1:
                # Nothing there (a label gone, a click the computer refused): looked at again only when this
                # screen changes, and the last click's own marks stay known.
                seen = {"th": th, "quiet": self._moved < ts - ANIM_S, "fresh": False, "own": own}
                after, recheck = ts, ts + RECHECK_S
                continue
            acted, seen, decided_on, landed, last = time.time(), None, th, out.get("at"), s.line
            history.append(f"{s.line.replace(chr(10), '; ')} → {out['results'][-1][:120]}")
            # By any id: a list that draws its buttons anew gives them new ids each time (verify7: tcal's "1" four times).
            if not repeat and len(history) >= REPEATS and len({re.sub(r"#\d+", "#", h) for h in history[-REPEATS:]}) == 1:
                return f"stuck: {history[-1]} had no visible effect {REPEATS} times; " + "; ".join(history[:-REPEATS])
            if out["status"] == "error" and len(out["results"]) == 1:
                # Nothing ran (type with no field focused, a label not on screen): the screen the model
                # saw is still the current one, so decide again now rather than wait up to 1 s for a frame.
                after = ts - 1e-3
                continue
            t = out["timing"]
            # Only a frame captured after the command finished, and painted, can show what it did;
            # one from the gap before the repaint still shows the old screen and invites a repeat.
            # A command that loaded a page says when the new page went on screen.
            settle = 1 / 60 if repeat and landed else SETTLE_S
            after = self._settled = (out.get("shown_ts")
                                     or ready + (t["ready_to_start_ms"] + t["execution_ms"]) / 1000 + settle)
            if repeat and last.startswith("press ") and not out.get("shown_ts"):
                after -= settle
            elif (repeat and landed and out["status"] == "ok" and not out.get("shown_ts")
                  and last.startswith("click ") and "\n" not in last):
                after -= settle
                probe = th, landed, after
        if max_steps == 1 and out["status"] == "ok":
            return "done: " + history[0]
        return f"gave up after {max_steps} commands: " + "; ".join(history)

    async def locate(self, what: str) -> tuple[float, float, str, float] | None:
        """One look at the newest frame for something with no name to click it by ("the scissors icon"): its
        middle (0-1000), what the model reads it as, and the frame's capture time; None when it is not there."""
        predict = await self._route(False)
        frame, ts = self._frame
        s = await predict(await asyncio.to_thread(to_jpeg, frame), f"find {what}", [], max_tokens=24, system=LOCATE)
        self.log("fast_locate", what=what, frame_ts=ts, raw=s.raw, line=s.line, ms=round(s.total_ms))
        if not (m := re.fullmatch(r"click (\d+) (\d+)", s.line)):
            return None
        reading = re.search(r'"([^"]+)"', s.raw)
        return float(m[1]), float(m[2]), reading[1] if reading else "", ts

    async def by_sight(self, lines: list[str], out: dict, send: Send) -> dict:
        """A click by a name nothing on the screen bears ("the scissors icon", or a made-up "B"): found by sight
        on the newest frame and clicked there as a click by point, then the lines after it. It carries that name
        and the model's reading, so a trash can or a paper plane still asks the user first."""
        if out["status"] != "error" or not UNNAMED.match(out["results"][-1]):
            return out
        lines = expand(lines)  # the computer's results count these
        cmd = parse_line(lines[i := len(out["results"]) - 1])
        try:
            found = await self.locate(cmd.target)
        except Exception as e:  # a GPU stopped mid-session
            self.log("locate_failed", error=repr(e))
            found = None
        if found is None:
            out["results"][-1] += f"; nothing on the screen looks like {cmd.target!r} either"
            return out
        x, y, reading, ts = found
        desc = f"{cmd.target} ({reading})" if reading and reading.lower() not in cmd.target.lower() else cmd.target
        again = await send([f"{cmd.verb} {x:.0f} {y:.0f} {shlex.quote(desc)}", *lines[i + 1:]], ts)
        again["results"] = out["results"][:-1] + [f"nothing is named {cmd.target!r}; found by sight at ({x:.0f}, {y:.0f})",
                                                  *again["results"]]
        return again

    async def close(self) -> None:
        self.stop()
        if self.client is not None:
            await self.client.aclose()
        if self.http:
            await self.http.close()
            self.http = None
