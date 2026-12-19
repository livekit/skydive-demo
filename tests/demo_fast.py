"""Record the fast executor on Roy's path: ./run.sh, the voice page with its latency panel, and a
fake mic. Scenes: t7 (click the blue button every time it appears) and form (fill the test form
through do, then stop before submit).

    python -m tests.demo_fast t7 --out out/demo/fast
    python -m tests.demo_fast form --out out/demo/fast

Each scene writes <scene>/: page-video (what Roy sees), computer-video, client.jsonl, agent.jsonl,
mic.wav and numbers.json with the numbers taken from the logs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import time
from pathlib import Path

from playwright.async_api import async_playwright

from tests.live_path import ROOT, STATE_JS, RunSh, VoicePage, agent_in_room, load, speech_wav
from tests.run_task import FORM, REACTION, reaction_check

SCENES = {
    "t7": (REACTION, "Click the blue button every time it appears.", 70),
    "form": (FORM, "Fill in this form. Name Ada Lovelace, email ada at example dot com, track Training. "
                   "Don't submit it.", 35),
}


def pct(xs: list[float], q: float) -> float | None:
    return round(sorted(xs)[min(len(xs) - 1, int(q * len(xs)))]) if xs else None


async def scene(name: str, out: Path, port: int) -> dict:
    start_url, request, seconds = SCENES[name]
    room = f"f-demo-{name}-{int(time.time()) % 100000}"
    run_dir = out / name
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True)
    wav = run_dir / "mic.wav"
    speech = speech_wav(wav, [(6, request)], 6 + seconds)
    async with async_playwright() as pw:
        rs = RunSh(room, port, run_dir, record=True, start_url=start_url)
        await rs.ready()
        page = VoicePage(pw, wav, run_dir / "page-video")
        await agent_in_room(room, 60)  # press Start talking once Sky is there, as Roy would
        await page.open(port)
        await page.page.click("#join")
        t0 = time.time()
        await asyncio.sleep(seconds)
        state = await page.computer_state()
        ended = time.time()
        await asyncio.sleep(1)
        await page.close()
        await rs.ctrl_c()
    for video, dest in (("page-video", "voice-page.webm"), ("computer-video", "computer.webm")):
        files = sorted((run_dir / video).glob("*.webm"))
        if files:
            files[-1].rename(run_dir / dest)
            shutil.rmtree(run_dir / video)
    shutil.copy(ROOT / "out/agent" / f"{room}.jsonl", run_dir / "agent.jsonl")
    client, agent = load(run_dir / "client.jsonl"), load(run_dir / "agent.jsonl")
    done = [e for e in client if e["kind"] == "cmd_done" and e["status"] == "ok"]
    src = {e["cmd_id"]: e.get("source") for e in client if e["kind"] == "cmd_recv"}
    starts = sorted(e["start"] for e in client if e["kind"] == "action")
    fast_lat = [e["timing"]["capture_to_ready_ms"] + e["timing"]["ready_to_start_ms"] for e in done
                if src.get(e["cmd_id"]) == "fast"]
    # Speech end as the agent heard it: the last quiet start within the request.
    speech_end = max((e["since"] for e in agent if e["kind"] == "mic_quiet" and e["since"] < t0 + speech[0][1] + 1.5),
                     default=t0 + speech[0][1])
    numbers = {"room": room, "request": request, "speech_end_s_after_join": round(speech_end - t0, 2),
               "speech_end_to_first_action_s": round(starts[0] - speech_end, 2) if starts else None,
               "do_calls": [e.get("goal") for e in agent if e["kind"] == "do"],
               "commands": {s: sum(1 for e in done if src.get(e["cmd_id"]) == s) for s in ("fast", "model", "instant")},
               "fast_screen_to_action_ms": {"p50": pct(fast_lat, .5), "p95": pct(fast_lat, .95), "n": len(fast_lat),
                                            "within_200": sum(x <= 200 for x in fast_lat)},
               "final_state": {k: v for k, v in (state or {}).items() if k != "fields"} | {
                   "fields": {k: v for k, v in ((state or {}).get("fields") or {}).items() if k != "marks"}},
               "said": [e["text"] for e in agent if e["kind"] == "say_assistant"]}
    if name == "t7" and state:
        r = reaction_check(json.loads(state["fields"]["marks"]), client, ended)
        numbers["reaction"] = {k: v for k, v in r.items() if not k.endswith("_ms")} | {
            "change_to_action_ms": {"p50": pct(r["change_to_action_ms"], .5), "p95": pct(r["change_to_action_ms"], .95)},
            "change_to_mousedown_ms": {"p50": pct(r["change_to_mousedown_ms"], .5),
                                       "p95": pct(r["change_to_mousedown_ms"], .95)}}
    (run_dir / "numbers.json").write_text(json.dumps(numbers, indent=1))
    return numbers


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scene", choices=list(SCENES))
    ap.add_argument("--out", default="out/demo/fast")
    ap.add_argument("--port", type=int, default=8798)
    args = ap.parse_args()
    print(json.dumps(asyncio.run(scene(args.scene, ROOT / args.out, args.port)), indent=1))


if __name__ == "__main__":
    main()
