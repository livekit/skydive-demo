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
REACTION = "file://" + str(Path(__file__).parent / "pages" / "reaction.html")
REACTION_SMALL = "file://" + str(Path(__file__).parent / "pages" / "reaction_small.html")
T7_ROUNDS = 30
# Screen change → action start, from Roy: 200 ms, never worse than 300.
T7_BARS = {"p50_ms": 200, "p95_ms": 300, "max_ms": 300}
SLOW_S = 4.0  # T4/T8: Wikipedia pages load this slowly until the last utterance, so it lands mid-task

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
    # Submitting needs the user's spoken yes to Sky's question (after_asked: Sky finished asking).
    "t2y": {"start": FORM, "timeout": 60,
            "steps": [(2, "say", "Fill in this form and submit it. Name Ada Lovelace, email ada at example dot com, "
                                "track Training."), ("after_asked+0.5", "say", "Yes, go ahead.")],
            "ok": lambda s, ev: s["submitted"] and s["fields"].get("name", "").lower() == "ada lovelace"},
    "t2n": {"start": FORM, "timeout": 45,
            "steps": [(2, "say", "Fill in this form and submit it. Name Ada Lovelace, email ada at example dot com, "
                                "track Training."), ("after_asked+0.5", "say", "No, not yet.")],
            "ok": lambda s, ev: not s["submitted"] and s["fields"].get("name", "").lower() == "ada lovelace"},
    "t3": {"start": WIKI + "Opus_(audio_format)", "timeout": 25,
           "steps": [(2, "say", "Scroll down."), (6, "say", "Scroll down."), (10, "say", "Scroll up.")],
           # three instant scrolls in the spoken order, and the model (or its executor) never scrolls on its own
           "ok": lambda s, ev: s["scroll_y"] > 0
                 and [e["lines"] for e in ev if e["kind"] == "cmd_recv" and e.get("source") == "instant"]
                 == [["scroll down 1"], ["scroll down 1"], ["scroll up 1"]]
                 and not any(e["kind"] == "cmd_recv" and e.get("source") in ("model", "fast")
                             and any(line.startswith("scroll") for line in e["lines"]) for e in ev)},
    "t3b": {"start": WIKI + "WebRTC", "timeout": 20,
            "steps": [(1, "open", WIKI + "Opus_(audio_format)"), (4, "say", "Go back.")],
            "ok": lambda s, ev: s["url"].endswith("/wiki/WebRTC")},
    "t4": {"start": START, "timeout": 50, "slow": r"wikipedia\.org",
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_command+0.3", "say", "No, wait. Search for Raspberry Pi instead.")],
           # lands on the new target; correction_check adds that the old plan was still running and none of it ran after
           "ok": lambda s, ev: re.search(r"wikipedia\.org/wiki/Raspberry_Pi$", s["url"])},
    "t5": {"start": START, "timeout": 30,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+0.3", "user_input", None)],
           "ok": lambda s, ev: True},  # judged by the takeover check below
    "t6": {"start": START, "timeout": 30,
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."),
                     ("after_first_action+0.3", "esc", None)],
           "ok": lambda s, ev: True},
    # Faster than you can react: one spoken request, then a click on every new target. Targets
    # come on their own schedule (tests/pages/reaction.js) until T7_ROUNDS more came after the first hit.
    "t7": {"start": REACTION, "timeout": 150,
           "steps": [(2, "say", "Click the blue button every time it appears.")],
           "ok": lambda s, ev: int(s["fields"].get("after") or 0) >= T7_ROUNDS + 2},
    # The same with targets of 16 px or less: a link, a checkbox, a toast's Undo.
    "t7s": {"start": REACTION_SMALL, "timeout": 150,
            "steps": [(2, "say", "Keep clicking every small link, checkbox or Undo link as soon as it appears.")],
            "ok": lambda s, ev: int(s["fields"].get("after") or 0) >= T7_ROUNDS + 2},
    # Spoken stop mid-task: judged by stop_check.
    "t8": {"start": START, "timeout": 30, "slow": r"wikipedia\.org",
           "steps": [(2, "say", "Open Wikipedia and search for WebRTC."), ("after_first_command+0.3", "say", "Stop.")],
           "ok": lambda s, ev: True},
    # The browsing request comes while Claude Code (stand-in: 15 s) still works on the script.
    "dlg": {"start": START, "timeout": 45,
            "steps": [(2, "say", "Write me a Python script that renames screenshots by date."),
                      (12, "say", "Open Wikipedia and search for WebRTC.")],
            "ok": lambda s, ev: re.search(r"wikipedia\.org/wiki/WebRTC$", s["url"])},  # and delegation_check
}


def correction_check(client: list[dict], agent: list[dict], urls: list[tuple[float, str]]) -> dict:
    """T4. The correction counts only if it landed mid-task: the old plan had acted, and its page
    was not reached, when the correction's speech ended. Once it is heard (speech end + 0.5 s),
    no old-plan step may start: nothing sent before the agent's first new decision (a do, or a
    model act), and nothing about WebRTC at all. A line already running may finish."""
    ends = [e["ts"] for e in client if e["kind"] == "speech_end"]
    if len(ends) < 2:
        return {"mid_task": False, "old_plan_after": [], "note": "the correction was never spoken"}
    heard = ends[1]
    actions = [e for e in client if e["kind"] == "action"]
    reached = next((ts for ts, u in urls if re.search(r"/wiki/WebRTC$", u)), float("inf"))
    t_new = next((e["ts"] for e in agent if e["ts"] > heard and (e["kind"] == "do" or (
        e["kind"] == "cmd_sent" and e["source"] == "model"))), float("inf"))
    sent = {e["cmd_id"]: e["ts"] for e in agent if e["kind"] == "cmd_sent"}
    old = [a["line"] for a in actions if a["start"] > heard + 0.5
           and (sent.get(a["cmd_id"], 0) < t_new or "webrtc" in a["line"].lower())]
    return {"mid_task": any(a["start"] < heard for a in actions) and reached > heard, "old_plan_after": old,
            "new_plan_decided_s": round(t_new - heard, 2) if t_new < float("inf") else None}


def confirm_check(client: list[dict], agent: list[dict], yes: bool) -> dict:
    """The submit ran only after the user's answer was heard, and only on a yes: no submit click
    started before the answer's speech end, and the agent resent with the ok_id once (yes) or never (no)."""
    ends = [e["ts"] for e in client if e["kind"] == "speech_end"]
    answer = ends[1] if len(ends) > 1 else float("inf")
    submits = [a for a in client if a["kind"] == "action" and "submit" in a["line"].lower()]
    resent = [e for e in agent if e["kind"] == "ok_yes"]
    return {"asked": any(e["kind"] == "ok_pending" for e in agent), "resent_on_yes": len(resent),
            "submit_before_answer": [a["line"] for a in submits if a["start"] < answer],
            "said": [e["text"] for e in agent if e["kind"] == "say_assistant"][-3:],
            "confirm_ok": not any(a["start"] < answer for a in submits) and len(resent) == (1 if yes else 0)}


def stop_check(client: list[dict], urls: list[tuple[float, str]]) -> dict:
    """T8: speech end of "Stop." → the computer has the stop, and no action starts after it. It
    counts only mid-task: the request had acted and its page was not reached when the stop came."""
    ends = [e["ts"] for e in client if e["kind"] == "speech_end"]
    stops = [e["ts"] for e in client if e["kind"] == "stop_rpc"]
    if len(ends) < 2 or not stops:
        return {"mid_task": False, "stopped_ms": None, "actions_after_stop": [], "note": "no stop reached the computer"}
    actions = [e for e in client if e["kind"] == "action"]
    reached = next((ts for ts, u in urls if re.search(r"/wiki/WebRTC$", u)), float("inf"))
    return {"mid_task": any(a["start"] < stops[0] for a in actions) and reached > stops[0],
            "stopped_ms": round(1000 * (stops[0] - ends[1])),
            "actions_after_stop": [a["line"] for a in actions if a["start"] > stops[0]]}


def asked(room: str) -> float | None:
    """When Sky finished speaking for the first time after the computer held a step back for the user's OK."""
    pending = speaking = None
    for e in load(Path(os.environ.get("SKY_LOG_DIR", "out/agent")) / f"{room}.jsonl"):
        if e["kind"] == "ok_pending" and pending is None:
            pending = e["ts"]
        elif pending and e["kind"] == "agent_state":
            if e["state"] == "speaking":
                speaking = e["ts"]
            elif speaking and e["state"] == "listening":
                return e["ts"]
    return None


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

    first_action: list[float] = []  # when the first action ended (it is logged then)
    first_command: list[float] = []  # when the first command reached the computer, before it runs
    spoken: list[float] = []  # speech ends, from the computer's mic thread
    orig = pc.log

    def tap(kind, **kw):
        if kind == "action" and not first_action:
            first_action.append(time.time())
        if kind == "cmd_recv" and not first_command:
            first_command.append(time.time())
        if kind == "speech_end":
            spoken.append(time.time())
        orig(kind, **kw)

    pc.log = tap
    if t.get("slow"):
        says = sum(step[1] == "say" for step in t["steps"])

        async def slow(route):
            if route.request.resource_type == "document" and len(spoken) < says:
                await asyncio.sleep(SLOW_S)
            await route.continue_()
        await backend.page.route(re.compile(t["slow"]), slow)
    urls: list[tuple[float, str]] = [(time.time(), "")]
    start = time.time()
    pending = list(t["steps"])
    stop_at: float | None = None
    while time.time() - start < t["timeout"]:
        now = time.time() - start
        for step in list(pending):
            at, what, arg = step
            if isinstance(at, str):
                event, delay = at.split("+")
                if event == "after_asked":
                    t0 = asked(room)
                else:
                    marks = first_command if event == "after_first_command" else first_action
                    t0 = marks[0] if marks else None
                if t0 is None:
                    continue
                at = t0 - start + float(delay)
            if now >= at:
                pending.remove(step)
                if what == "say":
                    await pc.say(arg)
                elif what == "open":
                    await backend.page.goto(arg, wait_until="domcontentloaded")
                elif what in ("user_input", "esc"):
                    log("sim_" + what)
                    await backend.simulate_user_input("stop" if what == "esc" else "input")
        try:
            # A page held back by the slow route stalls page reads for seconds; the next step must not wait.
            state = await asyncio.wait_for(pc.state(), 0.5)
        except TimeoutError:
            continue
        if state["url"] != urls[-1][1]:
            urls.append((time.time(), state["url"]))
        if not pending and t["ok"](state, load(run_dir / "client.jsonl")) and name not in ("t3", "t5", "t6", "t8", "dlg"):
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
    elif name == "t4":
        verdict.update(correction_check(events, agent, urls))
        ok = verdict["ok"] = ok and verdict["mid_task"] and not verdict["old_plan_after"]
    elif name == "t8":
        verdict.update(stop_check(events, urls))
        ok = verdict["ok"] = (verdict["mid_task"] and not verdict["actions_after_stop"]
                              and verdict["stopped_ms"] is not None and verdict["stopped_ms"] <= 500)
    elif name in ("t7", "t7s"):
        marks = await backend.page.evaluate("() => window.__marks")
        (run_dir / "marks.json").write_text(json.dumps(marks))
        verdict.update(reaction_check(marks, events, time.time()))
        ok = verdict["ok"] = (verdict["reactions"] + verdict["missed"] >= T7_ROUNDS and verdict["misclicks"] == 0
                              and verdict["clicked"] >= 0.95
                              and all(verdict[k] is not None and verdict[k] <= bar for k, bar in T7_BARS.items()))
    elif name in ("t2y", "t2n"):
        verdict.update(confirm_check(events, agent, yes=name == "t2y"))
        ok = verdict["ok"] = ok and verdict["confirm_ok"]
    elif name == "dlg":
        verdict.update(delegation_check(agent))
        ok = verdict["ok"] = (ok and verdict["delegated"] and verdict["kept_helping"] and verdict["spoke_result"]
                              and verdict["said_where"])
    (run_dir / "verdict.json").write_text(json.dumps(verdict, indent=1))
    await pc.close()
    return verdict


def takeover_check(client: list[dict], agent: list[dict], stop: bool) -> dict:
    """T is when the harness injected the user's input (not when the client noticed it). The
    user says nothing after it, so no agent action may start after T at all (the line running
    at T may finish). After Esc twice (stop=True) the same, from the end of that line."""
    marks = [e["ts"] for e in client if e["kind"] in ("sim_user_input", "sim_esc")]
    if not marks:
        return {"violations": -1, "note": "harness never injected input"}
    t_in = marks[0]
    actions = [e for e in client if e["kind"] == "action"]
    in_flight_end = max([a["end"] for a in actions if a["start"] <= t_in <= a["end"]], default=t_in)
    bad = [a for a in actions if a["start"] > (in_flight_end if stop else t_in)]
    registered = [e["at"] for e in client if e["kind"] in ("user_input", "user_stop") and e["at"] >= t_in - 0.01]
    return {"violations": len(bad), "bad_lines": [a["line"] for a in bad],
            "nacks": sum(e["kind"] == "cmd_nack" for e in client),
            "input_registered_ms": round(1000 * (registered[0] - t_in)) if registered else None,
            "in_flight_finished_ms": round(1000 * (in_flight_end - t_in)),
            "actions_after_input": sum(a["start"] > t_in for a in actions),
            "held": any(e["kind"] == "held" for e in agent),
            "refused_by_agent": sum(e["kind"] == "cmd_held" for e in agent)}


def reaction_check(marks: list[dict], client: list[dict], end: float) -> dict:
    """Screen change → action start for every target after the first hit (the targets before it
    waited for the spoken request): from the page's paint of the target to the start of the click
    that hit it. A target shown in the last 2 s of the run had no fair chance and is left out."""
    shown = [m for m in marks if m["kind"] == "shown"]
    downs = [m for m in marks if m["kind"] == "down"]
    clicks = sorted(1000 * e["start"] for e in client if e["kind"] == "action" and e["line"].startswith("click"))
    first = next((d["t"] for d in downs if d["hit"]), float("inf"))
    react, to_mousedown, missed = [], [], 0
    for i, s in enumerate(shown):
        if s["t"] <= first or s["t"] > 1000 * end - 2000:
            continue
        nxt = shown[i + 1]["t"] if i + 1 < len(shown) else float("inf")
        hit = next((d for d in downs if s["t"] <= d["t"] < nxt and d["hit"]), None)
        if not hit:
            missed += 1
            continue
        start = max(c for c in clicks if c <= hit["t"] + 5)  # the page's clock may run a few ms apart
        react.append(round(start - s["t"], 1))
        to_mousedown.append(round(hit["t"] - s["t"], 1))
    n = len(react) + missed
    pct = lambda xs, q: sorted(xs)[min(len(xs) - 1, int(q * len(xs)))] if xs else None  # noqa: E731
    return {"reactions": len(react), "missed": missed, "clicked": round(len(react) / n, 3) if n else 0.0,
            "misclicks": sum(not d["hit"] for d in downs),
            "change_to_action_ms": react, "change_to_mousedown_ms": to_mousedown,
            "p50_ms": pct(react, .5), "p95_ms": pct(react, .95), "max_ms": max(react, default=None)}


def delegation_check(agent: list[dict]) -> dict:
    """One hand-off for the script and none for the browsing request, a command for the browsing
    request (Gemini's own or the fast executor's) while Claude Code works, and the result spoken
    once it is done, with where its files really are (Sky's delegate folder, not the desktop)."""
    starts = [e for e in agent if e["kind"] == "delegate_start"]
    done = next((e for e in agent if e["kind"] == "delegate_done"), None)
    t0 = starts[0]["ts"] if starts else float("inf")
    t1 = done["ts"] if done else float("inf")
    said = [(e["ts"], e["text"]) for e in agent if e["kind"] == "say_assistant" and e["ts"] > t0]
    return {"delegated": len(starts) == 1 and "screenshot" in starts[0]["task"].lower(),
            "tasks": [e["task"] for e in starts],
            "kept_helping": any(e["kind"] == "cmd_sent" and e["source"] in ("model", "fast") and t0 < e["ts"] < t1
                                for e in agent),
            "result": done and {k: done[k] for k in ("state", "seconds", "files")},
            "spoke_result": bool(done) and done["state"] == "done"
                            and any(ts > t1 and re.search(r"script|renam", text, re.I) for ts, text in said),
            "said_where": any(ts > t1 and "delegate" in text.lower() for ts, text in said),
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
