"""Run one scripted task against the running agent and judge it on page state.

    python -m tests.run_task t1 [--runs 3] [--headed] [--record]
    python -m tests.run_task dlg      # hand-off to Claude Code (a stand-in in t-* rooms)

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
# A blank tab, not google.com: Google answers repeated automated searches with its bot check
# (/sorry), which the agent must not solve, so runs failed on Google instead of on the agent.
START = "file://" + str(Path(__file__).parent / "pages" / "start.html")
WIKI = "https://en.wikipedia.org/wiki/"

TASKS = {
    "t1": {"start": START, "timeout": 45,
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
           # three instant scrolls in the spoken order, and the model never scrolls on its own
           "ok": lambda s, ev: s["scroll_y"] > 0
                 and [e["lines"] for e in ev if e["kind"] == "cmd_recv" and e.get("source") == "instant"]
                 == [["scroll down 1"], ["scroll down 1"], ["scroll up 1"]]
                 and not any(e["kind"] == "cmd_recv" and e.get("source") == "model"
                             and any(line.startswith("scroll") for line in e["lines"]) for e in ev)},
    "t3b": {"start": WIKI + "WebRTC", "timeout": 20,
            "steps": [(1, "open", WIKI + "Opus_(audio_format)"), (4, "say", "Go back.")],
            "ok": lambda s, ev: s["url"].endswith("/wiki/WebRTC")},
    "t4": {"start": START, "timeout": 50,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+1.0", "say", "No, wait. Search for Raspberry Pi instead.")],
           # lands on the new target, and nothing from the old plan runs once the correction is heard
           "ok": lambda s, ev: re.search(r"wikipedia\.org/wiki/Raspberry_Pi$", s["url"]) and not old_plan_after(ev)},
    "t5": {"start": START, "timeout": 30,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+0.3", "user_input", None)],
           "ok": lambda s, ev: True},  # judged by the takeover check below
    "t6": {"start": START, "timeout": 30,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+0.3", "esc", None)],
           "ok": lambda s, ev: True},
    # The browsing request comes while Claude Code (stand-in: 15 s) still works on the script.
    "dlg": {"start": START, "timeout": 45,
            "steps": [(2, "say", "Write me a Python script that renames screenshots by date."),
                      (12, "say", "Open Wikipedia and search for WebRTC.")],
            "ok": lambda s, ev: re.search(r"wikipedia\.org/wiki/WebRTC$", s["url"])},  # and delegation_check
}


def old_plan_after(events: list[dict]) -> list[dict]:
    starts = [e["ts"] for e in events if e["kind"] == "speech_end"]
    if len(starts) < 2:
        return []
    heard = starts[1]  # end of the correction
    return [e for e in events if e["kind"] == "action" and e["start"] > heard + 0.5 and "webrtc" in e["line"].lower()]


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open()] if path.exists() else []


async def join(name: str, run_dir: Path, headed: bool, record: bool, log: EventLog):
    """The server dispatches the agent only when a room is created, and a skipped dispatch never
    comes back (it skipped them while the worker reported full CPU). So a room the agent hasn't
    joined in 15 s is abandoned for a fresh one."""
    for _ in range(4):
        room = f"t-{name}-{int(time.time() * 1000) % 10_000_000}"
        backend = BrowserBackend(headless=not headed, start_url=TASKS[name]["start"],
                                 record_dir=str(run_dir / "video") if record else None)
        pc = Computer(backend, room, log)
        await pc.start(os.environ.get("LIVEKIT_URL", "ws://localhost:7880"), with_mic=True)
        t0 = time.time()
        while time.time() - t0 < 15:
            if any(p.identity.startswith("agent") for p in pc.room.remote_participants.values()):
                log("agent_joined")
                return room, backend, pc
            await asyncio.sleep(0.2)
        log("agent_not_dispatched", room=room)
        await pc.close()
    raise RuntimeError("agent never joined")


async def run_once(name: str, run_dir: Path, headed: bool, record: bool) -> dict:
    t = TASKS[name]
    run_dir.mkdir(parents=True, exist_ok=True)
    log = EventLog(str(run_dir / "client.jsonl"))
    room, backend, pc = await join(name, run_dir, headed, record, log)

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
        state = await pc.state()
        if not pending and t["ok"](state, load(run_dir / "client.jsonl")) and name not in ("t3", "t5", "t6", "dlg"):
            stop_at = stop_at or time.time()
            if time.time() - stop_at > 2:  # let trailing actions land so the log is complete
                break
        await asyncio.sleep(0.2)

    await asyncio.sleep(1.0)
    state = await pc.state()
    events = load(run_dir / "client.jsonl")
    ok = bool(t["ok"](state, events))
    verdict = {"task": name, "room": room, "ok": ok, "state": {k: state[k] for k in ("url", "scroll_y", "submitted")},
               "fields": state.get("fields"), "seconds": round(time.time() - start, 1),
               "load": round(os.getloadavg()[0], 1)}  # other work on this Mac slows every latency
    agent = load(Path(os.environ.get("SKY_LOG_DIR", "out/agent")) / f"{room}.jsonl")
    if name in ("t5", "t6"):
        verdict.update(takeover_check(events, agent, stop=name == "t6"))
        ok = verdict["ok"] = verdict["violations"] == 0
    elif name == "dlg":
        verdict.update(delegation_check(agent))
        ok = verdict["ok"] = ok and verdict["delegated"] and verdict["kept_helping"] and verdict["spoke_result"]
    (run_dir / "verdict.json").write_text(json.dumps(verdict, indent=1))
    await pc.close()
    return verdict


def takeover_check(client: list[dict], agent: list[dict], stop: bool) -> dict:
    """T is when the harness injected the user's input (not when the client noticed it).
    A violation is an action starting after T from a command the agent sent before the model
    could have seen any frame captured after T. After Esc twice (stop=True) no action may
    start at all once the line in flight has finished."""
    marks = [e["ts"] for e in client if e["kind"] in ("sim_user_input", "sim_esc")]
    if not marks:
        return {"violations": -1, "note": "harness never injected input"}
    t_in = marks[0]
    seen = [e["ts"] for e in agent if e["kind"] == "frame_pushed" and e["frame_ts"] > t_in]
    t_seen = seen[0] if seen else float("inf")
    sent = {e["cmd_id"]: e["ts"] for e in agent if e["kind"] == "cmd_sent"}
    actions = [e for e in client if e["kind"] == "action"]
    in_flight_end = max([a["end"] for a in actions if a["start"] <= t_in <= a["end"]], default=t_in)
    if stop:
        bad = [a for a in actions if a["start"] > in_flight_end]
    else:
        bad = [a for a in actions if a["start"] > t_in and sent.get(a["cmd_id"], 0) < t_seen]
    registered = [e["at"] for e in client if e["kind"] in ("user_input", "user_stop") and e["at"] >= t_in - 0.01]
    return {"violations": len(bad), "bad_lines": [a["line"] for a in bad],
            "nacks": sum(e["kind"] == "cmd_nack" for e in client),
            "input_registered_ms": round(1000 * (registered[0] - t_in)) if registered else None,
            "in_flight_finished_ms": round(1000 * (in_flight_end - t_in)),
            "actions_after_input": sum(a["start"] > t_in for a in actions)}


def delegation_check(agent: list[dict]) -> dict:
    """One hand-off for the script and none for the browsing request, an act for the browsing
    request while Claude Code works, and the result spoken once it is done."""
    starts = [e for e in agent if e["kind"] == "delegate_start"]
    done = next((e for e in agent if e["kind"] == "delegate_done"), None)
    t0 = starts[0]["ts"] if starts else float("inf")
    t1 = done["ts"] if done else float("inf")
    said = [(e["ts"], e["text"]) for e in agent if e["kind"] == "say_assistant" and e["ts"] > t0]
    return {"delegated": len(starts) == 1 and "screenshot" in starts[0]["task"].lower(),
            "tasks": [e["task"] for e in starts],
            "kept_helping": any(e["kind"] == "cmd_sent" and e["source"] == "model" and t0 < e["ts"] < t1 for e in agent),
            "result": done and {k: done[k] for k in ("state", "seconds", "files")},
            "spoke_result": bool(done) and done["state"] == "done"
                            and any(ts > t1 and re.search(r"script|renam", text, re.I) for ts, text in said),
            "said": [f"{ts - t0:+.1f}s {text}" for ts, text in said]}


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
