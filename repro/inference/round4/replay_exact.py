"""#59: replay #54's exact Flash decision inputs through direct Gemini and LiveKit Inference.

Run from wt/skydive-inf4 with env.sh sourced (SKY_INFERENCE=stt loads both keys):
    python replay_exact.py CASES OUT.jsonl
Arms: flash (direct), inf (text then image, inf-r4), infold (image first, as before inf-r4), live (the logged answer).
Rows match wt/skydive-oss tests/replay_brain.py, so its `score` reads them.
"""
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
from livekit.agents import inference  # noqa: E402

from sky import text_brain as brain  # noqa: E402

merge = False
chat = inference.LLM.chat


def old_order(self, **kw):
    ctx = kw["chat_ctx"]
    if merge and len(ctx.items) == 3:  # put the image back into the prompt's message: the SDK then sends it first
        ctx.items[1].content.append(ctx.items.pop().content[0])
    return chat(self, **kw)


inference.LLM.chat = old_order


async def main(cases: Path, out: Path) -> None:
    global merge
    log = lambda *a, **k: None  # noqa: E731
    models = {"flash": brain.Flash(log, True), "inf": brain.InferenceFlash(log, True), "infold": brain.InferenceFlash(log, True)}
    done = {(r["case"], r["arm"]) for r in map(json.loads, open(out))} if out.exists() else set()
    files = sorted(cases.glob("*.json"))
    with open(out, "a") as f:
        for n, path in enumerate(files):
            case = json.loads(path.read_text())
            jpeg = path.with_suffix(".jpg").read_bytes() if case["image"] else None
            row = lambda arm, ms, d, err=None: {"case": path.stem, "arm": arm, "ms": ms, "error": err, "first_ms": None,  # noqa: E731
                                                "usage": d and d.pop("usage", None), "decision": d,
                                                "logged": case["decision"], "why": case["why"]}
            if (path.stem, "live") not in done:
                f.write(json.dumps(row("live", case["ms"], dict(case["decision"]))) + "\n")
            arms = list(models)
            for arm in arms[n % 3:] + arms[:n % 3]:
                if (path.stem, arm) in done:
                    continue
                m = models[arm]
                m.systems = {False: case["system"], True: case["system"]}
                m.schema = brain.schema(case["executor"])
                merge = arm == "infold"
                t0 = time.perf_counter()
                try:
                    d, err = await m(case["prompt"], jpeg), None
                except Exception as e:  # noqa: BLE001 - one failed call is a row, not the end of the replay
                    d, err = None, repr(e)[:300]
                f.write(json.dumps(row(arm, round(1000 * (time.perf_counter() - t0)), d, err)) + "\n")
                f.flush()
            if n % 25 == 0:
                print(f"{n}/{len(files)}", flush=True)
    for m in models.values():
        if hasattr(m, "aclose"):
            await m.aclose()


asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
