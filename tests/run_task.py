"""Run one scripted task against the running agent and judge it on page state.

    python -m tests.run_task t1 [--runs 3] [--headed] [--record]

Speech comes from macOS `say` published as the computer's mic, so every run is the same
input. The verdict reads the page (URL, form fields), never what the agent says.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
from pathlib import Path

from sky.browser import BrowserBackend
from sky.client import Computer
from sky.log import EventLog

FORM = "file://" + str(Path(__file__).parent / "pages" / "form.html")
WIKI = "https://en.wikipedia.org/wiki/"

TASKS = {
    "t1": {"start": "https://www.google.com/", "timeout": 45,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC.")],
           "ok": lambda s, ev: re.search(r"wikipedia\.org/wiki/WebRTC$", s["url"])},
    "t2": {"start": FORM, "timeout": 60,
           "steps": [(2, "say", "Fill in this form. Name Ada Lovelace, email ada at example dot com, "
                               "track Training. Don't submit it.")],
           "ok": lambda s, ev: (s["fields"].get("name", "").lower() == "ada lovelace"
                                and s["fields"].get("email", "").lower() == "ada@example.com"
                                and s["fields"].get("track") == "Training" and not s["submitted"])},
    "t3": {"start": WIKI + "Opus_(audio_format)", "timeout": 25,
           "steps": [(2, "say", "Scroll down."), (6, "say", "Scroll down."), (10, "say", "Scroll up.")],
           "ok": lambda s, ev: s["scroll_y"] > 0 and sum(1 for e in ev if e["kind"] == "cmd_recv"
                                                         and e.get("source") == "instant") >= 3},
    "t3b": {"start": WIKI + "WebRTC", "timeout": 20,
            "steps": [(1, "open", WIKI + "Opus_(audio_format)"), (4, "say", "Go back.")],
            "ok": lambda s, ev: s["url"].endswith("/wiki/WebRTC")},
    "t4": {"start": "https://www.google.com/", "timeout": 50,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+1.0", "say", "No, wait. Search for Raspberry Pi instead.")],
           "ok": lambda s, ev: re.search(r"wikipedia\.org/wiki/Raspberry_Pi$", s["url"])},
    "t5": {"start": "https://www.google.com/", "timeout": 30,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+0.3", "user_input", None)],
           "ok": lambda s, ev: True},  # judged by the takeover check below
    "t6": {"start": "https://www.google.com/", "timeout": 30,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+0.3", "esc", None)],
           "ok": lambda s, ev: True},
}


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open()] if path.exists() else []


async def run_once(name: str, run_dir: Path, headed: bool, record: bool) -> dict:
    t = TASKS[name]
    room = f"t-{name}-{int(time.time() * 1000) % 10_000_000}"
    run_dir.mkdir(parents=True, exist_ok=True)
    log = EventLog(str(run_dir / "client.jsonl"))
    backend = BrowserBackend(headless=not headed, start_url=t["start"],
                             record_dir=str(run_dir / "video") if record else None)
    pc = Computer(backend, room, log)
    await pc.start(os.environ.get("LIVEKIT_URL", "ws://localhost:7880"), with_mic=True)

    # Give the agent time to join and receive frames before speaking.
    t0 = time.time()
    while not any(p.identity.startswith("agent") for p in pc.room.remote_participants.values()):
        if time.time() - t0 > 20:
            raise RuntimeError("agent never joined")
        await asyncio.sleep(0.2)
    log("agent_joined")

    first_action: list[float] = []
    orig = pc.log

    def tap(kind, **kw):
        if kind == "action" and not first_action:
            first_action.append(time.time())
        orig(kind, **kw)

    pc.log = tap
    start = time.time()
    pending = list(t["steps"])
    stop_at: float | None = None
    while time.time() - start < t["timeout"]:
        now = time.time() - start
        for step in list(pending):
            at, what, arg = step
            if isinstance(at, str):
                if not first_action:
                    continue
                at = first_action[0] - start + float(at.split("+")[1])
            if now >= at:
                pending.remove(step)
                if what == "say":
                    await pc.say(arg)
                elif what == "open":
                    await backend.page.goto(arg, wait_until="domcontentloaded")
                elif what in ("user_input", "esc"):
                    log("sim_" + what)
                    await backend.simulate_user_input("stop" if what == "esc" else "input")
        state = await backend.state()
        if not pending and t["ok"](state, load(run_dir / "client.jsonl")) and name not in ("t3", "t5", "t6"):
            stop_at = stop_at or time.time()
            if time.time() - stop_at > 2:  # let trailing actions land so the log is complete
                break
        await asyncio.sleep(0.2)

    state = await backend.state()
    events = load(run_dir / "client.jsonl")
    ok = bool(t["ok"](state, events))
    verdict = {"task": name, "room": room, "ok": ok, "state": {k: state[k] for k in ("url", "scroll_y", "submitted")},
               "fields": state.get("fields"), "seconds": round(time.time() - start, 1)}
    if name in ("t5", "t6"):
        verdict.update(takeover_check(events))
        ok = verdict["ok"] = verdict["violations"] == 0 and verdict["guard_events"] > 0
    (run_dir / "verdict.json").write_text(json.dumps(verdict, indent=1))
    await pc.close()
    return verdict


def takeover_check(events: list[dict]) -> dict:
    """After a user input or stop at time T, no action may start from a command whose frame
    predates T. Nacks are the guard working."""
    marks = [e["at"] for e in events if e["kind"] in ("user_input", "user_stop")]
    if not marks:
        return {"violations": -1, "guard_events": 0, "note": "no user input registered"}
    t_in = marks[0]
    frame_of = {e["cmd_id"]: e["frame_ts"] for e in events if e["kind"] == "cmd_recv"}
    bad = [e for e in events if e["kind"] == "action" and e["start"] > t_in
           and frame_of.get(e["cmd_id"], 0) < t_in]
    guards = [e for e in events if e["kind"] == "cmd_nack"]
    after = [e for e in events if e["kind"] == "action" and e["start"] > t_in]
    return {"violations": len(bad), "guard_events": len(guards), "actions_after_input": len(after),
            "input_at": t_in}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks", nargs="+")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--out", default="out/runs")
    args = ap.parse_args()
    for name in args.tasks:
        for i in range(args.runs):
            run_dir = Path(args.out) / f"{name}-{time.strftime('%H%M%S')}-{i}"
            try:
                v = await run_once(name, run_dir, args.headed, args.record)
            except Exception as e:
                v = {"task": name, "ok": False, "error": repr(e)}
                run_dir.mkdir(parents=True, exist_ok=True)
                (run_dir / "verdict.json").write_text(json.dumps(v))
            print(json.dumps(v), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
