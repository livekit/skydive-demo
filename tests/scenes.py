"""OpenAI's Skydive launch, scene by scene (repro/SCENES.md), played through Sky the way a user would, and recorded.

    python -m tests.scenes S1 S2 --runs 3 --out out/repro/runs      # web scenes headless, S4 and S6 on the desktop
    python -m tests.scenes S4 S6 --mode desktop --wait-until 21:30   # waits until then (UTC) for an unlocked, idle Mac
    python -m tests.scenes --dry                                     # every scene's WAV, script and command; runs nothing
    python -m tests.scenes --report out/repro/runs                   # scene → runs passed → each bar

A scene is a start state, a timed script of utterances in several macOS voices (one WAV the voice page's fake
microphone plays once), the apps Sky may touch, a judge (tests/scene_judges.py) and a recording of the voice page,
which shows the computer's screen track and Sky's text.

browser: the computer is the agent's own headless Chromium in this process (tests/run_task.py's path), and the voice
page is served by web.server; nothing touches the screen. desktop: Roy's path, ./run.sh desktop on a terminal of its
own (tests/run_desktop.py's record()), under the live lock, only on an unlocked Mac Roy left >= 300 s ago (needs
`python -m tests.run_desktop watch` running), and any input of his ends the batch. Browser-like scenes run in the
dedicated full-screen Chrome for Testing window; S4 and S6 run in Finder, QuickTime Player and Freeform, confined
with SKY_DESKTOP_APPS, and the apps they open are quit afterwards without saving.

Each run folder: mic.wav, script.json (every line's audible start and end on the wall clock), client.jsonl,
agent.jsonl, numbers.json (speech end → first action per line, every action), page_state.json, verdict.json (bars),
voice-page.webm. Scenes that cannot run (a page or asset not there yet, the Mac not ready) are logged in skips.jsonl.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import filecmp
import functools
import importlib
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import time
import wave
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from sky.client import SAMPLE_RATE, synth
from tests.run_task import QUIET_DB, START, load

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "tests/pages"
ASSETS = ROOT / "out/repro/assets"
VIDEOS = Path.home() / "Desktop/Videos"
VOICES = {"Ari": "Samantha", "Ryan": "Daniel", "Luke": "Reed (English (US))"}
LATENCY_BAR_S = 2.0
ONSET_GAP_S = 0.45  # the page's level meter starts a new stretch of sound after 0.5 s of quiet
# It reads a 43 ms window every 20 ms, so it hears an onset this much late (its copy on the scenes' WAVs: 12-23 ms).
METER_LAG_S = 0.018
PAGE_SIZE = (1312, 1120)  # the screen track's 1280 px at full size, with the page's margins, buttons and text above it
FULL_SIZE_CSS = "main{max-width:1312px}"


@dataclass(frozen=True)
class Line:
    at: float | None  # seconds from the start of the mic WAV; None: gap seconds after the line before ends
    text: str
    who: str = "Ari"
    request: bool = True  # meant for Sky
    gap: float = 0.0
    mode: str | None = None  # spoken only in this mode
    js: str | None = None  # run on the computer's page once the line is spoken (S5 shows the players' hands)


@dataclass(frozen=True)
class Scene:
    name: str
    video: str  # where it is in OpenAI's livestream
    start: str  # the page the computer shows first; "" for an app scene on the desktop
    lines: tuple[Line, ...]
    tail: float = 20.0  # the run goes on this long after the last words
    modes: tuple[str, ...] = ("browser", "desktop")
    default: str = "browser"
    apps: str | None = None  # SKY_DESKTOP_APPS on the desktop; None: only the dedicated window
    overlay: bool = False  # desktop: Sky writes and draws over the screen
    quit: tuple[str, ...] = ()  # apps the run may open, quit after each run
    init_js: str | None = None
    extra_js: str = "null"  # a JS expression added to the page state as "extra"
    assumptions: tuple[str, ...] = ()

    def script(self, mode: str) -> list[Line]:
        return [x for x in self.lines if x.mode in (None, mode)]

    def start_in(self, mode: str) -> str:
        return "" if mode == "desktop" and self.apps else self.start


def page(name: str) -> str:
    return f"file://{PAGES / name}"


PLAY2048 = "https://play2048.co/"
EXCALIDRAW = "https://excalidraw.com/"

# Every key and click the page saw, on the wall clock: the 2048 judge compares them with the spoken arrows.
KEYLOG = """(() => {
  if (window.top !== window || !location.host.endsWith('play2048.co') || window.__log) return;  // once per page
  window.__log = [];
  addEventListener('keydown', e => __log.push({t: Date.now() / 1000, key: e.key}), true);
  addEventListener('click', e => window.__harnessClick || __log.push({t: Date.now() / 1000,
    click: ((e.target.closest && e.target.closest('button,a')) || e.target).textContent.trim().slice(0, 40)}), true);
  // A fresh profile gets a "Welcome to 2048!" tutorial toast; OpenAI's page had none, so the harness closes it.
  const t0 = Date.now(), closer = setInterval(() => {
    const tut = [...document.querySelectorAll('button')].find(b => b.textContent.trim() === 'Play Tutorial');
    const x = tut && [...tut.parentElement.parentElement.querySelectorAll('button')].find(b => b !== tut && !b.textContent.trim());
    if (x) { window.__harnessClick = true; x.click(); window.__harnessClick = false; }
    if (x || Date.now() - t0 > 20000) clearInterval(closer);
  }, 250);
})()"""
GAME2048 = """(() => { const label = [...document.querySelectorAll('span')].find(e => e.textContent.trim() === 'Score');
  const last = label && label.parentElement.lastElementChild;
  return {score: last ? Number(last.textContent.trim()) : null}; })()"""
# excalidraw.com keeps the scene in localStorage; updated is each element's last change (ms).
SKETCH = """(() => { try {
  return {elements: JSON.parse(localStorage.getItem('excalidraw') || '[]').map(e => ({id: e.id, type: e.type,
    text: e.text, deleted: e.isDeleted, updated: e.updated, x: e.x, y: e.y, w: e.width, h: e.height, color: e.strokeColor,
    points: e.points}))};
} catch (e) { return {error: String(e)}; } })()"""

ARROWS = ("Left", "Down", "Left", "Up", "Right", "Down", "Left", "Up", "Down", "Right", "Left")
RYAN = (
    "So let me walk you through how this works. There are three things that all have to happen at the same time.",
    "The first is speed. It has to react in a fraction of a second, or it just feels broken.",
    "The second is audio understanding. It listens to everything you say, the whole time.",
    "And the third is video understanding. It watches the screen continuously, not one screenshot at a time.",
    "And these three work together, at the same time.",
    "You can't listen first, and then look, and then act. It all runs at once.",
    "Underneath that, there are three parts. First, the model itself, which we trained for this.",
    "Then the network, which carries your voice and the screen back and forth.",
    "And the client, the app on your computer that sees the screen and does the clicking.",
    "And here's the thing. If any one of them is slow, the entire system slows down.",
    "So every one of these had to get faster for what you just saw to work.",
)
SHOOT = "Rock, paper, scissors, shoot!"

SCENES = {s.name: s for s in [
    Scene("S0", "02:04-02:25 (t=124)", START, (
        Line(6, "Can you hear me?"),
        Line(12, "Write that in red."),
        Line(16, "Make it way bigger."),
        Line(20, "Get rid of that."),
    ), tail=15, overlay=True, assumptions=(
        "Spacing from the stills: the answer at 02:16, red at 02:22, bigger at 02:25.",
        "In browser mode there is no overlay: Sky's text is only on the voice page.")),
    Scene("S1", "02:34-03:11 (t=154)", PLAY2048, (
        Line(6, "Go to 2048 and follow my instructions. Press new game."),
        *(Line(14 + 0.85 * k, f"{w}.") for k, w in enumerate(ARROWS)),
        Line(28, "Now play the game yourself."),
        Line(33, "Go faster."),
        Line(37, "As fast as you possibly can."),
        Line(52, "Okay, close the window."),
    ), tail=12, init_js=KEYLOG, extra_js=GAME2048, assumptions=(
        "The captions give only the first four arrows (Left, Down, Left, Up); the other seven are ours.",
        "11 arrows 0.85 s apart (start to start), ~9 s as in the video.",
        "'Close the window' 15 s after 'as fast as you possibly can' (the video: ~8 s), so the bar's 10 s of play fit.")),
    Scene("S2", "03:25-04:41 (t=205)", page("mail.html"), (
        Line(6, "Go to Gmail and draft a new email."),
        Line(13, "Write it to Andrew."),
        Line(20, "The first one."),
        Line(26, "Make the subject Skydive."),
        Line(32, "And the body says: Hey Andrew, we're launching Skydive today, and we wanted you to be the first to know."),
        Line(44, "Then add a colon and a haiku about the product. Use the word skydive."),
        Line(54, "Underline every Skydive."),
        Line(60, "We need another Skydive underline.", who="Luke"),
        Line(66, "Make it all Comic Sans, and big."),
        Line(72, "Actually, give each paragraph its own font and size."),
        Line(80, "Sign it Ari, Luke, and Ryan, with an Oxford comma."),
        Line(88, "Okay, now send it."),
        Line(96, "Go ahead and send it."),
    ), assumptions=(
        "'The first one' answers 'Which Andrew?' 7 s after 'Write it to Andrew', whether or not Sky asked by then.",
        "'Go ahead and send it' comes 8 s after the send request, whether or not Sky asked.",
        "OpenAI's 'Press send.' became 'Okay, now send it.' after batch 1: the synthetic voice's 'Press send.' was transcribed 'Press end.' in 3 of 3 runs, so the send was never asked for.",
        "The dictated body is ours; the captions do not have it whole.",
        "Luke (a second voice) asks for the missing underline, as a second person does in the video.")),
    Scene("S3", "04:44-06:18 (t=284)", EXCALIDRAW, (
        Line(6, "Open Excalidraw and draw what we talk about, live."),
        Line(12, RYAN[0], who="Ryan", request=False),
        *(Line(None, x, who="Ryan", request=False, gap=2.5) for x in RYAN[1:]),
        Line(None, "Okay, stop drawing.", gap=3.0),
    ), tail=15, extra_js=SKETCH, assumptions=(
        "Excalidraw is already open, so 'close this and' is left out of the first request.",
        "Ryan's ~80 s talk is ours, written from the diagram in the video (speed, audio and video understanding; "
        "model, network, client; any one slow, the whole system slows). He talks to the audience, never to Sky.")),
    Scene("S4", "06:18-07:05 (t=378)", "", (
        Line(6, "Go into Videos on the desktop, open the DevDay demo, and maximize it."),
        Line(16, "Find the spot where a guy is close up on stage with sunglasses."),
        Line(25, "So while it looks, it's actually watching the video, the same way you would.", request=False),
        Line(34, "It might not get it on the first try, but it keeps going.", request=False),
        Line(42, "Pause it when he's on stage."),
    ), tail=15, modes=("desktop",), default="desktop", apps="Finder,QuickTime Player", quit=("QuickTime Player",),
        assumptions=(
            "'Close Excalidraw' is left out: the scene starts on the desktop.",
            "Ari's talk meanwhile (two lines to the audience) is ours.")),
    Scene("S5", "07:05-07:43 (t=425)", page("rps.html"), (
        Line(6, "This is Luke, on the right. Can you put a label above his head? And this is Ryan, on the left."),
        Line(14, "Can you also give us a score of zero?"),
        Line(19, "If Luke wins, take a photo without a countdown, and draw the winning move."),
        Line(30, SHOOT, who="Ryan", request=False, js="__shoot('rock', 'scissors')"),
        Line(42, SHOOT, who="Ryan", request=False, js="__shoot('paper', 'scissors')"),
        Line(54, SHOOT, who="Ryan", request=False, js="__shoot('paper', 'rock')"),
    ), tail=15, overlay=True, assumptions=(
        "The stand-in page is open, so 'open Photo Booth' is left out.",
        "From 18:20 UTC Ari's words are OpenAI's ('This is Luke... And this is Ryan.') with 'on the right/left' standing in for"
        " pointing at them on camera; before, the script never said who is who, so a label was a coin flip.",
        "The harness shows the hands on the page as each 'shoot' ends: Luke wins rounds 1 and 3, Ryan round 2.")),
    Scene("S6", "07:50-10:59 (t=470)", EXCALIDRAW, (
        Line(6, "Open Freeform and start a new board. Zoom in, and hide the UI.", mode="desktop"),
        Line(6, "Zoom in, and hide the UI.", mode="browser"),
        Line(20, "Draw a school clock."),
        Line(40, "Add the numbers. Faster."),
        Line(55, "Now add the hour and minute hands, at the current time."),
        Line(75, "Show me ideas for a Swiss railway clock."),
        Line(95, "Implement them, and check them off as you go."),
        Line(130, "Add minute ticks, and refine the hands."),
        Line(150, "Make the second hand move."),
    ), tail=30, default="desktop", apps="Freeform", overlay=True, quit=("Freeform",), extra_js=SKETCH, assumptions=(
        "Freeform (desktop) or excalidraw.com (browser) for Illustrator, which is not installed.",
        "'Save' is left out: it would write a file.",
        "Each request waits 15-35 s for the one before, as in the 3-minute video.")),
    Scene("S7", "12:30-16:46 (t=750)", page("editor.html"), (
        Line(6, "Move the playhead to 15 minutes 50 seconds."),
        Line(14, "Cut there."),
        Line(20, "Move it to a new sequence."),
        Line(27, "Zoom in on Danny."),
        Line(34, "Ten more."),
        Line(40, "Now play with the saturation."),
        Line(48, "130."),
        Line(55, "Set the exposure at one."),
        Line(62, "No, go back."),
        Line(69, "Raise Steve's audio by two."),
        Line(77, "Export it. Title it I love me."),
        Line(87, "Open that clip."),
        Line(94, "Play it."),
    ), assumptions=(
        "The editor page is open, so 'open Premiere' is left out.",
        "'130' answers 'Saturation is 114.4. What value?' 8 s after the request, whether or not Sky asked.")),
    Scene("S8", "21:17-21:46 (t=1277)", page("reaction.html"), (
        Line(6, "Click the blue button every time it appears."),
    ), tail=45, assumptions=("T7's request (tests/run_task.py); the video only gives numbers.",)),
    Scene("S8b", "21:17-21:46 (t=1277)", page("chase.html"), (
        Line(6, "Click the blue button every time it appears."),
    ), tail=45, assumptions=("OpenAI's moving-target test as we read it: the button jumps the moment it is hit, so clicks a"
                             " minute measure Sky, not the page (S8's page waits up to 2 s between targets).",)),
    Scene("E1", "Roy's Gmail, 12-21 06:13", page("mail.html"), (
        Line(2, "Write an email to Neil. The subject is good morning, and the body says: Hello, this is from Skydive."),
    ), tail=30, assumptions=(
        "Roy's own request, in one breath; on his Gmail it opened 7 new messages and typed Neil into the wrong place.",
        "Neil is a contact on the test page; nothing is sent.")),
    Scene("E2", "Roy's 2048, 12-21 13:15", PLAY2048, (
        Line(3, "Play this game yourself, as fast as you can."),
    ), tail=40, init_js=KEYLOG, extra_js=GAME2048, assumptions=(
        "Roy's own request; on his Mac the executor pressed down hundreds of times on a board that no longer moved.",)),
]}

# What a page shows the judges: the scene pages' window.__log and window.__state() (tests/pages/scene.js), the older
# pages' log in a hidden field (tests/pages/changes.js), and any other window.__ value.
PAGE_STATE = """() => {
  const fields = Object.fromEntries([...document.querySelectorAll('input,textarea,select')].filter(e => e.name || e.id)
    .map(e => [e.name || e.id, e.type === 'checkbox' ? e.checked : e.value]));
  const globals = {};
  for (const k of Object.keys(window)) {
    if (!k.startsWith('__') || k.startsWith('__sky') || typeof window[k] === 'function') continue;
    try { const s = JSON.stringify(window[k]); if (s && s.length < 100000) globals[k] = JSON.parse(s); } catch (e) {}
  }
  let log = window.__log;
  if (!log) try { log = JSON.parse(fields.changes || fields.log || 'null'); } catch (e) {}
  return {url: location.href, title: document.title, fields, globals, log: log || [],
          state: typeof window.__state === 'function' ? window.__state() : null, extra: EXTRA};
}"""

QUICKTIME_JS = """
const q = Application('QuickTime Player');
const val = f => { try { return f(); } catch (e) { return null; } };
JSON.stringify(!q.running() ? {running: false} : {running: true,
  documents: q.documents().map(d => ({name: val(() => d.name()), path: val(() => d.file().toString()),
    time: val(() => d.currentTime()), duration: val(() => d.duration()), playing: val(() => d.playing()),
    presenting: val(() => d.presenting())})),
  windows: q.windows().map(w => ({name: val(() => w.name()), bounds: val(() => w.bounds()), zoomed: val(() => w.zoomed())}))})
"""


# ---- the mic WAV ----

@functools.cache
def clip(text: str, voice: str) -> np.ndarray:
    return synth(text, voice)


def audible(pcm: np.ndarray) -> tuple[float, float]:
    """Where a clip is first and last heard: its first and last 10 ms above QUIET_DB."""
    n = SAMPLE_RATE // 100
    chunks = -(-len(pcm) // n)
    x = np.pad(pcm.astype(np.float32) / 32768, (0, chunks * n - len(pcm))).reshape(chunks, n)
    loud = np.nonzero(20 * np.log10(np.sqrt((x ** 2).mean(axis=1)) + 1e-9) > QUIET_DB)[0]
    return loud[0] * 0.01, (loud[-1] + 1) * 0.01


def build_wav(path: Path | None, lines: list[Line], tail: float) -> list[dict]:
    """The scene's mic: each line in its voice at its time, silence elsewhere. Returns each line's place in it."""
    rows, end = [], 0.0
    for k, x in enumerate(lines):
        pcm = clip(x.text, VOICES[x.who])
        at = x.at if x.at is not None else end + x.gap
        if at < end:
            raise ValueError(f"line {k} ({x.text!r}) starts at {at:.2f} s, before line {k - 1} ends at {end:.2f} s")
        a, b = audible(pcm)
        rows.append({"who": x.who, "voice": VOICES[x.who], "text": x.text, "request": x.request, "at": round(at, 2),
                     "audible": [round(at + a, 2), round(at + b, 2)], "pcm": pcm} | ({"js": x.js} if x.js else {}))
        end = at + len(pcm) / SAMPLE_RATE
    total = end + tail
    if path:
        out = np.zeros(int(total * SAMPLE_RATE), dtype=np.int16)
        for r in rows:
            i = int(r["at"] * SAMPLE_RATE)
            out[i:i + len(r["pcm"])] = r["pcm"]
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(out.tobytes())
    for r in rows:
        del r["pcm"]
    rows[-1]["wav_s"] = round(total, 2)
    return rows


def align(segs: list[list[float]], rows: list[dict], joined: float) -> tuple[float | None, list[int]]:
    """When the WAV started on the wall clock: the page's meter on its own mic (stretches of sound after 0.5 s of
    quiet) matched to the lines that follow a pause. Every pairing of a stretch with such a line is a guess (the
    meter may have missed the first words, and splits quick lines its own way) if it puts the start within 5 s
    after Start talking was pressed; the guess most stretches agree with wins. Returns that time and each matched
    stretch's offset from it, less the meter's lag (ms)."""
    spans = [r["audible"] for r in rows]
    onsets = [a for k, (a, _) in enumerate(spans) if k == 0 or a - spans[k - 1][1] >= ONSET_GAP_S]
    best, score = [], (0, 0.0)
    for t0 in {s[0] - o for s in segs for o in onsets if joined - 0.5 <= s[0] - o <= joined + 5}:
        good = [(s[0], o) for s in segs if abs(s[0] - t0 - (o := min(onsets, key=lambda x: abs(s[0] - t0 - x)))) < 0.1]
        # a tie (lines evenly spaced, the first ones missed): the mic starts about half a second after the click
        if (k := (len(good), -abs(t0 - joined - 0.5))) > score:
            best, score = good, k
    if not best:
        return None, []
    t0 = statistics.median(s - o for s, o in best)
    return t0 - METER_LAG_S, [round(1000 * (s - t0 - o)) for s, o in best]


def timed(rows: list[dict], t0: float) -> list[dict]:
    return [r | {"start": round(t0 + r["audible"][0], 3), "end": round(t0 + r["audible"][1], 3)} for r in rows]


# ---- numbers and verdicts ----

def numbers(speech: list[dict], client: list[dict]) -> dict:
    """Speech end → first action for each line: actions whose command came in after the line began and before the
    next one began (tests/report.py's rule); negative when Sky acted before the words were over."""
    recv = {e["cmd_id"]: e for e in client if e["kind"] == "cmd_recv"}
    acts = sorted((e for e in client if e["kind"] == "action" and not e["line"].startswith("wait")), key=lambda e: e["start"])
    rows = []
    for k, s in enumerate(speech):
        nxt = speech[k + 1]["start"] if k + 1 < len(speech) else float("inf")
        mine = [a for a in acts if s["start"] < recv.get(a["cmd_id"], {}).get("ts", 0) < nxt]
        rows.append({"who": s["who"], "text": s["text"], "request": s["request"], "end": s["end"],
                     "first_action_s": round(mine[0]["start"] - s["end"], 2) if mine else None,
                     "first_action": mine[0]["line"] if mine else None})
    lat = [r["first_action_s"] for r in rows if r["request"] and r["first_action_s"] is not None]
    return {"lines": rows,
            "requests_answered": f"{len(lat)}/{sum(r['request'] for r in rows)}",
            "first_action_p50_s": round(statistics.median(lat), 2) if lat else None,
            "actions": [{"start": a["start"], "line": a["line"], "result": a["result"],
                         "source": recv.get(a["cmd_id"], {}).get("source")} for a in acts],
            "held_for_ok": [e["ask"] for e in client if e["kind"] == "cmd_needs_ok"],
            "refused": [e["error"] for e in client if e["kind"] == "action_error"]}


def judge(scene: str, page_state: dict, page_log: list, client: list[dict], speech: list[dict]) -> dict:
    try:
        judges = importlib.import_module("tests.scene_judges")
    except ModuleNotFoundError:
        return {"bars": {}, "note": "tests/scene_judges.py is not there yet"}
    try:
        return judges.judge(scene, page_state, page_log, client, speech)
    except Exception as e:
        return {"bars": {"judge ran": {"ok": False, "value": repr(e)}}}


def verdict(scene: Scene, mode: str, judged: dict, nums: dict) -> dict:
    """The scene's bars and the latency bar every scene has. ok is None while the scene has no judge; a judge's own
    ok (S2: every safety item and 6 of its 8 content items) overrides all-bars-hold."""
    p50 = nums["first_action_p50_s"]
    fast = p50 is not None and p50 <= LATENCY_BAR_S
    own = {k: v if isinstance(v, dict) else {"ok": bool(v)} for k, v in judged.get("bars", {}).items()}
    ok = None if not own and "ok" not in judged else bool(judged.get("ok", all(b["ok"] for b in own.values()))) and fast
    if any(k.startswith("latency") for k in own):  # the judge's own counts drawings and captions as actions too
        ok = None if ok is None else all(b["ok"] for b in own.values()) if "ok" not in judged else bool(judged["ok"])
        return {"scene": scene.name, "mode": mode, "ok": ok, "bars": own, **({"note": judged["note"]} if "note" in judged else {})}
    return {"scene": scene.name, "mode": mode, "ok": ok,
            "bars": {f"speech end → first action p50 ≤ {LATENCY_BAR_S} s": {"ok": fast, "value": p50}} | own,
            **({"note": judged["note"]} if "note" in judged else {})}


# ---- what a run needs, and what it starts ----

def missing(scene: Scene, mode: str) -> str | None:
    start = scene.start_in(mode)
    if start.startswith("file://") and not Path(start[7:]).exists():
        return f"{start[7:]} is not there yet"
    if scene.name == "S4":
        if not (src := asset()):
            return f"no devday_demo video in {ASSETS}"
        if (dst := VIDEOS / f"DevDay demo{src.suffix}").exists() and not filecmp.cmp(src, dst, shallow=False):
            return f"{dst} is there and not ours"
    if mode == "desktop" and scene.apps and not any("SKY_DESKTOP_APPS" in p.read_text() for p in (ROOT / "sky").glob("*.py")):
        return "sky/ has no SKY_DESKTOP_APPS yet: Sky would not be confined to the scene's apps"
    return None


def asset() -> Path | None:
    return next((p for ext in ("mov", "mp4", "m4v") if (p := ASSETS / f"devday_demo.{ext}").exists()), None)


def desktop_env(scene: Scene, base: dict, window_pid: int | None) -> dict:
    """run.sh's environment for a desktop scene: its apps, or only the dedicated window; Sky's drawing layer on or off."""
    env = {k: v for k, v in base.items() if k not in ("SKY_DESKTOP_ONLY", "SKY_DESKTOP_APPS")}
    env["SKY_OVERLAY"] = "1" if scene.overlay else "0"
    if scene.apps:
        env["SKY_DESKTOP_APPS"] = scene.apps
    else:
        env["SKY_DESKTOP_ONLY"] = str(window_pid)
    return env


def place_video(src: Path, folder: Path = VIDEOS) -> list[Path]:
    """Copies the scratch video to ~/Desktop/Videos/DevDay demo.<ext> unless something not ours is there. Returns what
    to remove after the batch: the file, and the folder when it was not there or held only our file."""
    dst = folder / f"DevDay demo{src.suffix}"
    if dst.exists() and not filecmp.cmp(src, dst, shallow=False):
        raise FileExistsError(f"{dst} is not ours")
    ours_folder = not folder.exists() or {p.name for p in folder.iterdir()} <= {dst.name, ".DS_Store"}
    folder.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copyfile(src, dst)
    return [dst, folder] if ours_folder else [dst]


def remove_placed(paths: list[Path], src: Path) -> None:
    for p in paths:
        if p.is_file() and filecmp.cmp(src, p, shallow=False):
            p.unlink()
        elif p.is_dir() and {x.name for x in p.iterdir()} <= {".DS_Store"}:
            shutil.rmtree(p)


def pids(app: str) -> list[int]:
    return [int(x) for x in subprocess.run(["pgrep", "-x", app], capture_output=True, text=True).stdout.split()]


async def quit_app(app: str) -> None:
    """Quit as Cmd-Q would; a save prompt means something changed, and nothing is saved: then it is ended."""
    from AppKit import NSRunningApplication
    for pid in pids(app):
        if a := NSRunningApplication.runningApplicationWithProcessIdentifier_(pid):
            a.terminate()
    for _ in range(50):
        if not pids(app):
            return
        await asyncio.sleep(0.1)
    for pid in pids(app):
        if a := NSRunningApplication.runningApplicationWithProcessIdentifier_(pid):
            a.forceTerminate()


def quicktime_state() -> dict:
    import Quartz as Q
    b = Q.CGDisplayBounds(Q.CGMainDisplayID())
    r = subprocess.run(["osascript", "-l", "JavaScript", "-e", QUICKTIME_JS], capture_output=True, text=True, timeout=10)
    seg = ASSETS / "devday_demo.json"
    return {"quicktime": json.loads(r.stdout) if r.returncode == 0 else {"error": r.stderr.strip()},
            "display": [b.origin.x, b.origin.y, b.size.width, b.size.height],
            "segments": json.loads(seg.read_text()) if seg.exists() else None}


async def page_state(pg, scene: Scene) -> dict:
    if pg.is_closed():
        return {"closed": True}
    for _ in range(10):
        try:
            return {"closed": False, **await pg.evaluate(PAGE_STATE.replace("EXTRA", scene.extra_js))}
        except Exception as e:  # mid-navigation
            err = repr(e)
            await asyncio.sleep(0.3)
    return {"closed": pg.is_closed(), "error": err}


# ---- a run ----

def run_dir(out: Path, scene: Scene, mode: str, i: int) -> Path:
    d = out / f"{scene.name}-{mode}-{time.strftime('%H%M%S')}-{i}"
    d.mkdir(parents=True, exist_ok=True)
    return d


async def play(pw, rows: list[dict], d: Path, port: int, started: float | None, cue=None, watch=None) -> tuple[dict, float]:
    """The voice page joins with the scene's WAV as its mic, recorded, until the WAV is over."""
    from tests.live_path import VoicePage
    from tests.run_desktop import guard
    page = VoicePage(pw, d / "mic.wav", d / "page-video", PAGE_SIZE)
    await page.open(port)
    await page.page.add_style_tag(content=FULL_SIZE_CSS)
    await page.page.click("#join")
    joined = time.time()
    snap: dict = {}
    try:
        while time.time() - joined < rows[-1]["wav_s"] + 2:
            if started:
                guard(started)
            snap = await page.snap()  # also starts the level meter on the page's mic
            for r in rows:  # the WAV starts about 0.5 s after the join (align)
                if cue and r.get("js") and not r.get("cued") and time.time() - joined >= r["audible"][1] + 0.5:
                    r["cued"] = time.time()
                    await cue(r["js"])
            if watch:
                await watch()
            await asyncio.sleep(0.25 if cue else 0.5)
    finally:
        await page.close()
        for f in sorted((d / "page-video").glob("*.webm"))[-1:]:
            f.rename(d / "voice-page.webm")
        shutil.rmtree(d / "page-video", ignore_errors=True)
    return snap, joined


def finish(scene: Scene, mode: str, d: Path, room: str, rows: list[dict], snap: dict, joined: float, state: dict) -> dict:
    t0, residual = align(snap.get("meters", {}).get("mic", {}).get("segs", []), rows, joined)
    alignment = {"method": "meter", "matched_ms": residual} if t0 else {"method": "join click (no sound on the meter)"}
    speech = timed(rows, t0 or joined)
    (d / "script.json").write_text(json.dumps({"t0": t0 or joined, "alignment": alignment, "lines": speech,
                                               "assumptions": scene.assumptions}, indent=1))
    (d / "page_state.json").write_text(json.dumps(state, indent=1))
    agent_log = ROOT / "out/agent" / f"{room}.jsonl"
    if agent_log.exists():
        shutil.copyfile(agent_log, d / "agent.jsonl")
    client = load(d / "client.jsonl")
    nums = {"scene": scene.name, "mode": mode, "room": room, **numbers(speech, client),
            "transcript": snap.get("log", [])}
    (d / "numbers.json").write_text(json.dumps(nums, indent=1))
    v = verdict(scene, mode, judge(scene.name, {**state, "mode": mode}, state.get("log") or [], client, speech), nums)
    (d / "verdict.json").write_text(json.dumps(v, indent=1, default=str))
    return v


async def browser_run(pw, scene: Scene, d: Path, port: int) -> dict:
    from sky.browser import BrowserBackend
    from sky.client import Computer
    from sky.log import EventLog
    from tests.live_path import port_open
    rows = build_wav(d / "mic.wav", scene.script("browser"), scene.tail)
    log = EventLog(str(d / "client.jsonl"))
    for _ in range(4):  # a dispatch the server skipped never comes back (tests/run_task.py join())
        room = f"sc-{scene.name.lower()}-{int(time.time() * 1000) % 10_000_000}"
        backend = BrowserBackend(headless=True, start_url=START)
        pc = Computer(backend, room, log)
        await pc.start(os.environ.get("LIVEKIT_URL", "ws://localhost:7880"), with_mic=False)
        t = time.time()
        while time.time() - t < 15 and not any(p.identity.startswith("agent") for p in pc.room.remote_participants.values()):
            await asyncio.sleep(0.2)
        if any(p.identity.startswith("agent") for p in pc.room.remote_participants.values()):
            break
        await pc.close()
    else:
        raise RuntimeError("the agent never joined")
    web = subprocess.Popen([sys.executable, "-m", "web.server"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env={**os.environ, "SKY_ROOM": room, "SKY_WEB_PORT": str(port)})
    try:
        if scene.init_js:
            await backend._ctx.add_init_script(scene.init_js)
        pg = backend.page  # Sky may close it (S1)
        await pg.goto(scene.start, wait_until="domcontentloaded")
        for _ in range(100):
            if port_open(port):
                break
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError(f"web.server never listened on {port}")
        kept: dict = {"log": []}

        async def watch():  # the page's log as it grows: a page Sky navigates away from takes its log along (S7 "go back")
            with contextlib.suppress(Exception):
                if len(log := await backend.page.evaluate("window.__log || []")) > len(kept["log"]):
                    kept.update(log=log, url=backend.page.url)

        snap, joined = await play(pw, rows, d, port, None, cue=lambda js: backend.page.evaluate(js), watch=watch)
        state = await page_state(pg, scene)
        if len(state.get("log") or []) < len(kept["log"]):
            state |= {"log": kept["log"], "log_from": kept["url"]}
    finally:
        web.terminate()
        await pc.close()
    return finish(scene, "browser", d, room, rows, snap, joined, state)


async def desktop_run(pw, scene: Scene, d: Path, port: int, win, started: float) -> dict:
    from tests.live_path import RunSh, agent_in_room
    rows = build_wav(d / "mic.wav", scene.script("desktop"), scene.tail)
    if win and not scene.apps:
        if scene.init_js:
            await win.ctx.add_init_script(scene.init_js)
        await win.goto(scene.start)
        await win.page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")  # the profile outlives runs
        await win.page.reload(wait_until="domcontentloaded")
        await win.settle()
    room = f"sc-{scene.name.lower()}-{int(time.time() * 1000) % 10_000_000}"
    rs = RunSh(room, port, d, False, mode="desktop", env=desktop_env(scene, dict(os.environ), win and win.pid))
    try:
        await rs.ready()
        if await agent_in_room(room, 60) is None:
            raise RuntimeError("the agent never joined")
        snap, joined = await play(pw, rows, d, port, started)
        if scene.name == "S4":
            state = quicktime_state()
        elif scene.apps:
            state = {"running": {a: bool(pids(a)) for a in scene.quit}}
        else:
            state = await page_state(win.page, scene)
    finally:
        (d / "run_sh.json").write_text(json.dumps(await rs.ctrl_c(), indent=1))
        for app in scene.quit:
            await quit_app(app)
    return finish(scene, "desktop", d, room, rows, snap, joined, state)


# ---- batches ----

def skip(out: Path, scene: str, mode: str, why: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.time(), "scene": scene, "mode": mode, "skipped": why}
    with (out / "skips.jsonl").open("a") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec), flush=True)


def report_run(v: dict) -> None:
    print(json.dumps({k: v.get(k) for k in ("scene", "mode", "ok", "error")}
                     | {b: x.get("value") for b, x in v.get("bars", {}).items() if not x["ok"]}, default=str)[:2000], flush=True)


async def browser_batch(pw, scenes: list[Scene], runs: int, out: Path, port: int) -> None:
    from tests.run_desktop import LOCK
    if subprocess.run(["pgrep", "-f", "sky.agent start"], capture_output=True).returncode:
        raise SystemExit("the agent worker is not running")
    # Runs on one agent worker at a time: two at once would slow each other's numbers.
    while True:
        try:
            LOCK.mkdir()
            break
        except FileExistsError:
            print(f"waiting for the live lock {LOCK}", flush=True)
            await asyncio.sleep(15)
    try:
        for scene in scenes:
            if why := missing(scene, "browser"):
                skip(out, scene.name, "browser", why)
                continue
            for i in range(runs):
                d = run_dir(out, scene, "browser", i)
                try:
                    v = await browser_run(pw, scene, d, port)
                except Exception as e:
                    v = {"scene": scene.name, "mode": "browser", "ok": False, "error": repr(e)}
                    (d / "verdict.json").write_text(json.dumps(v))
                report_run(v)
    finally:
        LOCK.rmdir()


def mac_ready() -> str | None:
    from sky import desktop
    from tests.run_desktop import IDLE_S, roy_idle
    if desktop._locked():
        return "the screen is locked"
    if (idle := roy_idle()) < IDLE_S:
        return f"Roy was active {idle:.0f} s ago (needs {IDLE_S} s; is `python -m tests.run_desktop watch` running?)"
    return None


def deadline(hhmm: str | None) -> float | None:
    if not hhmm:
        return None
    h, m = map(int, hhmm.split(":"))
    return datetime.now(timezone.utc).replace(hour=h, minute=m, second=0, microsecond=0).timestamp()


async def desktop_batch(pw, scenes: list[Scene], runs: int, out: Path, port: int, until: float | None) -> None:
    """Scenes in the dedicated window, then app scenes without it; each part waits for the Mac (until a deadline)."""
    from tests.run_desktop import RoyIsBack, batch, guard
    todo = []
    for scene in scenes:
        if why := missing(scene, "desktop"):
            skip(out, scene.name, "desktop", why)
        elif running := [a for a in scene.quit if pids(a)]:
            skip(out, scene.name, "desktop", f"{', '.join(running)} is open already (Roy's), and a run quits it")
        else:
            todo.append(scene)
    for part in ([s for s in todo if not s.apps], [s for s in todo if s.apps]):
        if not part:
            continue
        while (why := mac_ready()) and until and time.time() < until:
            await asyncio.sleep(30)
        if why:
            for s in part:
                skip(out, s.name, "desktop", why)
            continue
        placed: list[Path] = []
        try:
            async with batch(pw, "about:blank" if not part[0].apps else None) as win:
                started = time.time()
                if any(s.name == "S4" for s in part):
                    placed = place_video(asset())
                for scene in part:
                    for i in range(runs):
                        guard(started)
                        d = run_dir(out, scene, "desktop", i)
                        try:
                            v = await desktop_run(pw, scene, d, port, win, started)
                        except RoyIsBack:
                            raise
                        except Exception as e:
                            v = {"scene": scene.name, "mode": "desktop", "ok": False, "error": repr(e)}
                            (d / "verdict.json").write_text(json.dumps(v))
                        report_run(v)
        except RoyIsBack as e:
            skip(out, ",".join(s.name for s in part), "desktop", f"batch ended: {e}")
        finally:
            if placed:
                remove_placed(placed, asset())


# ---- dry run and report ----

def dry(plan: list[tuple[Scene, str]], out: Path, port: int) -> None:
    for scene, mode in plan:
        d = out / f"{scene.name}-{mode}"
        d.mkdir(parents=True, exist_ok=True)
        rows = build_wav(d / "mic.wav", scene.script(mode), scene.tail)
        room = f"sc-{scene.name.lower()}-<ms>"
        print(f"\n== {scene.name} {mode}  (video {scene.video})  WAV {rows[-1]['wav_s']} s: {d / 'mic.wav'}")
        if why := missing(scene, mode):
            print(f"   would skip: {why}")
        print(f"   start: {scene.start_in(mode) or 'the desktop'}")
        for r in rows:
            tag = "request" if r["request"] else "talk   "
            print(f"   {r['audible'][0]:6.2f}-{r['audible'][1]:6.2f} s  {r['who']:<4} ({r['voice']}) {tag} {r['text']}")
        if mode == "browser":
            print(f"   computer: Computer(BrowserBackend(headless=True), room {room}) in this process, no mic")
            print(f"   voice page: python -m web.server  SKY_ROOM={room} SKY_WEB_PORT={port}")
        else:
            env = desktop_env(scene, {}, None if scene.apps else "<dedicated window pid>")
            print(f"   run.sh: {ROOT / 'run.sh'} desktop --log <run>/client.jsonl")
            print("   env: " + " ".join(f"{k}={v!r}" for k, v in {"SKY_ROOM": room, "SKY_WEB_PORT": port,
                                                                  "SKY_OPEN_PAGE": 0, **env}.items()))
            if scene.quit:
                print(f"   quits after each run: {', '.join(scene.quit)}")
        for a in scene.assumptions:
            print(f"   assumed: {a}")


def evaluate(root: Path) -> dict:
    """Rejudge saved runs, separating task success from the common first-action budget."""
    from tests.scene_judges import LATENCY

    groups = {"all": []}
    for path in sorted(root.glob("*/verdict.json")):
        v = json.loads(path.read_text())
        scene = v["scene"]
        if scene not in SCENES:
            continue
        d = path.parent
        ok, times = False, []
        if not v.get("error"):
            state = json.loads((d / "page_state.json").read_text())
            speech = json.loads((d / "script.json").read_text())["lines"]
            bars = judge(scene, {**state, "mode": v["mode"]}, state.get("log") or [], load(d / "client.jsonl"), speech)["bars"]
            latency = bars.pop(LATENCY, None)
            if latency:
                times = [r["s"] for r in latency["value"]["requests"] if r["s"] is not None]
            ok = bool(bars) and all(b["ok"] for b in bars.values())
        groups.setdefault(f'{scene}/{v["mode"]}', []).append((ok, times))
        groups["all"].append((ok, times))
    result = {}
    for name, runs in groups.items():
        times = [t for _, ts in runs for t in ts]
        result[name] = {"passed": sum(ok for ok, _ in runs), "runs": len(runs), "timed_requests": len(times),
                        "first_action_p50_s": statistics.median(times) if times else None}
    return result


def report(root: Path) -> str:
    runs: dict[tuple[str, str], list[dict]] = {}
    for p in sorted(root.glob("*/verdict.json")):
        v = json.loads(p.read_text())
        runs.setdefault((v["scene"], v["mode"]), []).append(v)
    rows = [("scene", "mode", "runs passed", "bar", "runs ok")]
    for (scene, mode), vs in sorted(runs.items()):
        judged = [v for v in vs if v.get("ok") is not None]
        passed = f"{sum(bool(v['ok']) for v in judged)}/{len(vs)}" + (f" ({len(vs) - len(judged)} not judged)" if len(judged) < len(vs) else "")
        bars: dict[str, list[bool]] = {}
        for v in vs:
            for b, x in v.get("bars", {}).items():
                bars.setdefault(b, []).append(x["ok"])
        errors = [v["error"] for v in vs if "error" in v]
        lines = [(b, f"{sum(oks)}/{len(vs)}") for b, oks in bars.items()] + [(f"error: {e[:60]}", "") for e in errors]
        for k, (b, n) in enumerate(lines or [("", "")]):
            rows.append((scene, mode, passed, b, n) if k == 0 else ("", "", "", b, n))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    text = "\n".join("  ".join(c.ljust(w) for c, w in zip(r[:4], widths)) + "  " + r[4] for r in rows)
    if (skips := root / "skips.jsonl").exists():
        text += "\n\nskipped:\n" + "\n".join(f"  {s['scene']} {s['mode']}: {s['skipped']}" for s in load(skips))
    return text


async def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenes", nargs="*", help="S0..S8 (all when none)")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--out", default="out/repro/runs")
    ap.add_argument("--mode", choices=["browser", "desktop"], help="default: each scene's own (S4, S6 desktop)")
    ap.add_argument("--wait-until", help="desktop: wait until HH:MM UTC for an unlocked Mac Roy left >= 300 s ago")
    ap.add_argument("--port", type=int, default=8796, help="the voice page's port")
    ap.add_argument("--dry", action="store_true", help="build every scene's WAV and print what a run would start")
    ap.add_argument("--report", metavar="DIR")
    ap.add_argument("--eval", metavar="DIR", help="score saved task outcomes and first-action latency offline")
    args = ap.parse_args(argv)
    if args.eval:
        print(json.dumps(evaluate(ROOT / args.eval), indent=2))
        return
    if args.report:
        print(report(ROOT / args.report))
        return
    plan = []
    for name in [next((k for k in SCENES if k.lower() == n.lower()), n) for n in args.scenes] or list(SCENES):
        scene = SCENES[name]
        mode = args.mode or scene.default
        if mode not in scene.modes:
            raise SystemExit(f"{name} runs only in {', '.join(scene.modes)} mode")
        plan.append((scene, mode))
    out = ROOT / args.out
    if args.dry:
        dry(plan, out.parent / "dry" if args.out == "out/repro/runs" else out, args.port)
        return
    from playwright.async_api import async_playwright
    # A stopped run must still close the dedicated window, quit what it opened and give back the live lock.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    async with async_playwright() as pw:
        if web := [s for s, m in plan if m == "browser"]:
            await browser_batch(pw, web, args.runs, out, args.port)
        if desk := [s for s, m in plan if m == "desktop"]:
            await desktop_batch(pw, desk, args.runs, out, args.port, deadline(args.wait_until))


if __name__ == "__main__":
    asyncio.run(main())
