"""Screen change → action start for the fast executor, end to end on the browser backend over
a real LiveKit room, with the model on its GPU server.

The computer (sky/client.py and sky/browser.py) runs here; the executor runs in its own process,
like the agent, and gets its goal directly (no Gemini). Tasks:
  react  a button appears at a random place after a random pause; click it each time (30 s)
  spin   the same, with a loading spinner turning right before the button appears
  form   fill the local form and stop before submit
  wiki   search Wikipedia for WebRTC
  t7, t7s  run_task's reaction pages (big button; 14 px link, checkbox, toast), targets on their own clock
  anim   t7s with a spinner and a blinking caret that never stop; anim-bar adds a sweeping progress bar

    python -m tests.bench_fast --url https://...modal.host --task react [--fps 30 --mbps 10]
    python -m tests.bench_fast --fake 165 --task anim [--cell 64 --changed 12 --anim 0 --recheck 3]

--fake MS answers "wait" after MS ms from a local stand-in for the model server: how often the
executor calls the model, and how soon after a target's paint it looks at a frame showing it.
--cell/--changed/--anim/--recheck override sky/fast.py's change test (the old one: 64 12 0 3).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from livekit import rtc

from sky.client import Computer, token
from sky.fast import FastExecutor, to_jpeg
from sky.log import EventLog
from sky.protocol import RPC_ACT
from sky import fast as fast_mod
from tests.profile_path import URL, ProbeBackend, ProbeComputer, page_url, private_room

PAGES = Path(__file__).parent / "pages"
FORM = "file://" + str((PAGES / "form.html").resolve())
SMALL_GOAL = "Click every small link, checkbox or Undo link as soon as it appears."
TASKS = {
    "t7": (lambda: f"file://{(PAGES / 'reaction.html').resolve()}", "Click the blue button every time it appears.", 60),
    "t7s": (lambda: f"file://{(PAGES / 'reaction_small.html').resolve()}", SMALL_GOAL, 60),
    "anim": (lambda: f"file://{(PAGES / 'reaction_small.html').resolve()}?anim", SMALL_GOAL, 40),
    "anim-bar": (lambda: f"file://{(PAGES / 'reaction_small.html').resolve()}?anim=bar", SMALL_GOAL, 40),
    "react": (lambda: page_url("react"), "Click the blue button every time it appears.", 30),
    "spin": (lambda: page_url("spin"), "Click the blue button every time it appears.", 30),
    "form": (lambda: FORM, "Register Ada Lovelace, ada@example.com, track Training. Do not submit.", 60),
    "wiki": (lambda: "https://en.wikipedia.org/wiki/Main_Page", "Search Wikipedia for WebRTC.", 60),
    # The same two tasks as concrete steps, the way Gemini could hand them over.
    "form-steps": (lambda: FORM, ('Type "Ada Lovelace" into Full name, type "ada@example.com" into Email, pick '
                                  '"Training" in Track. Then you are done; do not submit.'), 60),
    "wiki-steps": (lambda: "https://en.wikipedia.org/wiki/Main_Page",
                   'Type "WebRTC" into the "Search Wikipedia" box, press enter, and stop on the WebRTC article.', 60),
}


REPEAT = ("react", "spin", "t7", "t7s", "anim", "anim-bar")


async def fake_model(ms: float) -> str:
    """A stand-in for the model server that answers "wait" after ms."""
    from aiohttp import web

    async def chat(request):
        await request.read()
        await asyncio.sleep(ms / 1000)
        r = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await r.prepare(request)
        for d in ({"choices": [{"delta": {"content": "wait"}}]}, {"choices": [], "usage": {"prompt_tokens": 0}}):
            await r.write(f"data: {json.dumps(d)}\n\n".encode())
        await r.write(b"data: [DONE]\n\n")
        return r

    app = web.Application(client_max_size=2**24)
    app.router.add_post("/v1/chat/completions", chat)
    app.router.add_get("/health", lambda request: web.Response(text="ok"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


async def agent(room_name: str, url: str, task: str, log_path: str) -> None:
    if url.startswith("fake:"):
        url = await fake_model(float(url[5:]))
    log = EventLog(log_path)
    room = rtc.Room()
    _, goal, seconds = TASKS[task]

    async def send(lines: list[str], frame_ts: float) -> dict:
        ready, cid = time.time(), uuid.uuid4().hex[:8]
        payload = {"cmd_id": cid, "lines": lines, "frame_ts": frame_ts, "ready_ts": ready, "source": "fast"}
        log("cmd_sent", cmd_id=cid, lines=lines, frame_ts=frame_ts, ready=ready)
        out = json.loads(await room.local_participant.perform_rpc(
            destination_identity="computer", method=RPC_ACT, payload=json.dumps(payload), response_timeout=30))
        log("cmd_result", cmd_id=cid, status=out["status"], results=out["results"], timing=out["timing"])
        return out

    fast = FastExecutor(url, send, log, max_steps=1000 if task in REPEAT else 20)

    last: list[rtc.VideoFrame] = []

    async def read(track: rtc.Track) -> None:
        async for ev in rtc.VideoStream(track):
            if ev.metadata and ev.metadata.user_timestamp:  # the first frames can come without it
                cap = ev.metadata.user_timestamp / 1e6
                log("frame_recv", capture=cap)
                fast.offer(ev.frame, cap)
                last[:] = [ev.frame]

    room.on("track_subscribed", lambda track, pub, p: asyncio.create_task(read(track))
            if track.kind == rtc.TrackKind.KIND_VIDEO else None)
    await room.connect(URL, token("agent-fast", room_name))
    await fast.warm()
    await asyncio.sleep(2)  # the start page settles
    log("goal", goal=goal)
    try:
        result = await asyncio.wait_for(fast.run(goal, repeat=task in REPEAT), seconds)
    except TimeoutError:
        result = "time up"
    log("result", result=result)
    if last:  # what the executor saw last, for runs that end oddly
        Path(log_path).with_name("last_frame.jpg").write_bytes(to_jpeg(last[0]))
    await fast.close()
    await room.disconnect()


def load(p: Path) -> list[dict]:
    return [json.loads(line) for line in p.open()] if p.exists() else []


def pct(xs: list[float], q: float) -> float | None:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None


def analyze(run: Path) -> dict:
    ag, cl = load(run / "agent.jsonl"), load(run / "client.jsonl")
    recv = {round(e["capture"], 6): e["ts"] for e in ag if e["kind"] == "frame_recv"}
    sent = {e["cmd_id"]: e for e in ag if e["kind"] == "cmd_sent"}
    steps = {round(e["frame_ts"], 6): e for e in ag if e["kind"] == "fast_step"}
    cmd = {e["cmd_id"]: e for e in cl if e["kind"] == "cmd_recv"}
    seg: dict[str, list[float]] = {k: [] for k in (
        "capture_to_action_start", "capture_to_agent_recv", "recv_to_executor_pick", "jpeg_encode",
        "model_call_to_first_token", "first_token_to_reply", "model_call_total", "rpc_to_client", "client_to_start")}
    goal_at = next(e["ts"] for e in ag if e["kind"] == "goal")
    for e in cl:
        if e["kind"] != "action" or e["i"] != 0 or e["cmd_id"] not in sent:
            continue  # a command's later lines (type after click) are not reactions to a frame
        s = sent[e["cmd_id"]]
        if s["frame_ts"] < goal_at:
            continue  # the first step reacts to the goal arriving, not to a screen change
        cap = round(s["frame_ts"], 6)
        st = steps.get(cap)
        ms = lambda a, b: 1000 * (b - a)
        seg["capture_to_action_start"].append(ms(s["frame_ts"], e["start"]))
        if cap in recv:
            seg["capture_to_agent_recv"].append(ms(s["frame_ts"], recv[cap]))
        if st:
            seg["recv_to_executor_pick"].append(ms(recv.get(cap, st["got"]), st["got"]))
            seg["jpeg_encode"].append(ms(st["got"], st["jpeg_ready"]))
            seg["model_call_to_first_token"].append(ms(st["jpeg_ready"], st["first"] or st["reply"]))
            seg["first_token_to_reply"].append(ms(st["first"] or st["reply"], st["reply"]))
            seg["model_call_total"].append(ms(st["jpeg_ready"], st["reply"]))
        seg["rpc_to_client"].append(ms(s["ready"], cmd[e["cmd_id"]]["ts"]))
        seg["client_to_start"].append(ms(cmd[e["cmd_id"]]["ts"], e["start"]))
    lat = seg["capture_to_action_start"]
    out = {
        "actions": len(lat),
        "model_steps": sum(1 for e in ag if e["kind"] == "fast_step"),
        "lines": [e["line"] for e in ag if e["kind"] == "fast_step"],
        "result": next((e["result"] for e in ag if e["kind"] == "result"), None),
        "within_200ms": round(sum(x <= 200 for x in lat) / len(lat), 3) if lat else None,
        "within_300ms": round(sum(x <= 300 for x in lat) / len(lat), 3) if lat else None,
        "segments_ms": {k: {"p50": pct(v, .5), "p95": pct(v, .95), "n": len(v)} for k, v in seg.items()},
        "raw_ms": seg,
    }
    marks = run / "marks.json"
    if marks.exists():
        m = json.loads(marks.read_text())
        shown = [x for x in m if x["kind"] == "shown" and x["t"] >= 1000 * goal_at]  # earlier ones waited for the goal
        downs = [x for x in m if x["kind"] == "down"]
        react = []
        for i, s in enumerate(shown):
            nxt = shown[i + 1]["t"] if i + 1 < len(shown) else float("inf")
            hit = next((d for d in downs if s["t"] <= d["t"] < nxt and d["hit"]), None)
            if hit:
                react.append(hit["t"] - s["t"])
        out["raw_ms"]["paint_to_click"] = react
        looks = [e for e in ag if e["kind"] == "fast_step"]
        first_look = [next((1000 * e["jpeg_ready"] - s["t"] for e in looks if 1000 * e["frame_ts"] >= s["t"]), None)
                      for s in shown]
        seen = [x for x in first_look if x is not None]
        out["raw_ms"]["paint_to_look"] = seen
        out["looks"] = {"calls_per_s": round(len(looks) / (looks[-1]["jpeg_ready"] - looks[0]["jpeg_ready"]), 2)
                        if len(looks) > 1 else None, "targets": len(shown), "looked_at": len(seen),
                        "paint_to_look_ms_p50": pct(seen, .5), "paint_to_look_ms_p95": pct(seen, .95),
                        "paint_to_look_ms_max": round(max(seen), 1) if seen else None}
        out["react"] = {"targets": len(shown), "hit": len(react), "misses": sum(not d["hit"] for d in downs),
                        "paint_to_click_ms_p50": pct(react, .5), "paint_to_click_ms_p95": pct(react, .95),
                        "paint_to_click_ms_mean": round(statistics.mean(react), 1) if react else None}
    return out


async def run(args) -> Path:
    room_name = f"fast-bench-{args.task}-{int(time.time())}"
    run_dir = Path("out/fast/e2e") / room_name
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "config.json").write_text(json.dumps(vars(args)))
    await private_room(room_name)
    backend = ProbeBackend(headless=True, start_url=TASKS[args.task][0]())
    log = EventLog(str(run_dir / "client.jsonl"))
    pc = (ProbeComputer(backend, room_name, log, fps=args.fps, bitrate=int(args.mbps * 1e6), pace=args.pace) if args.fps
          else Computer(backend, room_name, log))
    await pc.start(URL, with_mic=False)
    tune = [x for k in ("cell", "changed", "anim", "recheck", "scale", "preempt") if getattr(args, k) is not None
            for x in (f"--{k}", str(getattr(args, k)))]
    proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "tests.bench_fast", "--agent", room_name,
                                                "--url", f"fake:{args.fake}" if args.fake else args.url, "--task",
                                                args.task, "--log", str(run_dir / "agent.jsonl"), *tune)
    await proc.wait()
    state = await pc.state()
    (run_dir / "state.json").write_text(json.dumps(state))
    if args.task in REPEAT:
        (run_dir / "marks.json").write_text(json.dumps(await backend.page.evaluate("() => window.__marks")))
    await pc.close()
    return run_dir


def verdict(task: str, state: dict, result: str | None) -> bool:
    if task.startswith("form"):
        f = state["fields"]
        return (f.get("name") == "Ada Lovelace" and f.get("email") == "ada@example.com" and f.get("track") == "Training"
                and not state["submitted"] and (result or "").startswith("done"))
    if task.startswith("wiki"):
        return urlparse(state["url"]).path == "/wiki/WebRTC"
    return True


def pool(runs: list[str]) -> dict:
    """Pooled percentiles over several runs' summaries (run each with --analyze first)."""
    raw: dict[str, list[float]] = {}
    hits = targets = misses = 0
    for r in runs:
        s = json.loads((Path(r) / "summary.json").read_text())
        for k, v in s["raw_ms"].items():
            raw.setdefault(k, []).extend(v)
        if "react" in s:
            hits, targets, misses = hits + s["react"]["hit"], targets + s["react"]["targets"], misses + s["react"]["misses"]
    lat = raw["capture_to_action_start"]
    return {"runs": len(runs), "hits": hits, "targets": targets, "misses": misses,
            "within_200ms": round(sum(x <= 200 for x in lat) / len(lat), 3),
            "within_300ms": round(sum(x <= 300 for x in lat) / len(lat), 3),
            **{k: {"p50": pct(v, .5), "p95": pct(v, .95), "n": len(v)} for k, v in raw.items()}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("SKY_FAST_URL"))
    ap.add_argument("--task", choices=list(TASKS), default="react")
    ap.add_argument("--fps", type=float, help="publish the screen at this framerate (ProbeComputer) instead of client.py's")
    ap.add_argument("--mbps", type=float, default=10)
    ap.add_argument("--pace", action="store_true", help="with --fps: coalesce frames to that rate instead of letting the encoder drop")
    ap.add_argument("--agent", help=argparse.SUPPRESS)
    ap.add_argument("--log", help=argparse.SUPPRESS)
    ap.add_argument("--analyze")
    ap.add_argument("--pool", nargs="+", help="pooled percentiles over these run directories")
    ap.add_argument("--fake", type=float, help="a local stand-in model that answers wait after this many ms")
    ap.add_argument("--cell", type=int)
    ap.add_argument("--changed", type=float)
    ap.add_argument("--anim", type=float)
    ap.add_argument("--recheck", type=float)
    ap.add_argument("--scale", type=float, help="the model sees the screen at this size (SKY_FAST_SCALE)")
    ap.add_argument("--preempt", type=int, help="1: a real change cancels a look made while waiting")
    args = ap.parse_args()
    if args.pool:
        print(json.dumps(pool(args.pool), indent=1))
        return
    for k, name in (("cell", "CELL"), ("changed", "CHANGED"), ("anim", "ANIM_S"), ("recheck", "RECHECK_S"),
                    ("scale", "SCALE"), ("preempt", "PREEMPT")):
        if getattr(args, k) is not None:
            setattr(fast_mod, name, getattr(args, k))
    if args.agent:
        asyncio.run(agent(args.agent, args.url, args.task, args.log))
        return
    run_dir = Path(args.analyze) if args.analyze else asyncio.run(run(args))
    summary = analyze(run_dir)
    task = json.loads((run_dir / "config.json").read_text())["task"]
    summary["task_ok"] = verdict(task, json.loads((run_dir / "state.json").read_text()), summary["result"])
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    print(run_dir)
    print(json.dumps({k: v for k, v in summary.items() if k != "raw_ms"}, indent=1))


if __name__ == "__main__":
    main()
