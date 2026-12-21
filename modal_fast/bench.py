"""One screenshot + goal → one command line, against a model server: latency and accuracy on the
grounding set (modal_fast/grounding.py). Runs inside the GPU container (engine latency) and
from this Mac through the tunnel (what the executor will see).

    python -m modal_fast.bench URL NAME [--reps 3]     → out/fast/vlm/NAME.json
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import time
from pathlib import Path

import aiohttp

from sky.fast import step
from sky.protocol import parse_line

# Coordinates only: this measures seeing where things are. The executor may also click by label,
# which the computer resolves from the DOM or accessibility tree.
SYSTEM = """You operate a computer by looking at its screen. The screenshot shows a browser window with its address bar at the top.
Reply with exactly one command and nothing else. The commands, with examples:
click 500 300        click the point 500/1000 across and 300/1000 down the screenshot
type "hello world"   type into the focused field; click the field first
press enter          also: press tab, press escape, press backspace
scroll down          also: scroll up
wait                 nothing to do on this screen yet
done                 the goal is reached. Never submit or send anything the goal does not ask for."""


def judge(expect: dict, reply: str) -> bool:
    return any(judge_line(expect, line) for line in reply.splitlines())


def judge_line(expect: dict, line: str) -> bool:
    verb = line.split()[0]
    if verb != expect["verb"]:
        return False
    if verb in ("done", "wait"):
        return True
    cmd = parse_line(line)
    if "box" in expect:
        x0, y0, x1, y1 = expect["box"]
        return cmd.x is not None and x0 <= cmd.x <= x1 and y0 <= cmd.y <= y1
    if verb == "type":
        return expect["text"].lower() in (cmd.text or "").lower()
    if verb == "press":
        return (cmd.text or "").lower() in (expect["text"], "return")
    return True


def pct(xs: list[float], q: float) -> float | None:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None


def shrink(jpeg: bytes, scale: float) -> bytes:
    from PIL import Image

    img = Image.open(io.BytesIO(jpeg))
    img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def unique(jpeg: bytes, k: int) -> bytes:
    from PIL import Image, ImageDraw

    # A one-pixel change does not survive JPEG and resizing, and the server then reuses its
    # cached image encoding; a small coloured square in the bottom-left corner does.
    img = Image.open(io.BytesIO(jpeg))
    ImageDraw.Draw(img).rectangle((0, img.height - 24, 23, img.height - 1), fill=(k * 37 % 256, k * 91 % 256, k * 53 % 256))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


async def run(url: str, items_dir: Path, reps: int = 3, scale: float = 1.0) -> dict:
    items = [json.loads(line) for line in (items_dir / "items.jsonl").open()]
    images = {i["image"]: (items_dir / i["image"]).read_bytes() for i in items}
    if scale != 1:
        images = {k: shrink(v, scale) for k, v in images.items()}
    # Every executor frame is a new image, so no request may reuse the server's cache of an
    # earlier one: each gets its own visibly different copy.
    fresh = {(it["id"], rep): unique(images[it["image"]], rep * 1000 + k)
             for rep in range(reps) for k, it in enumerate(items)}
    rows = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as http:
        await step(http, url, images[items[0]["image"]], items[0]["goal"], items[0]["history"], system=SYSTEM)  # warm-up
        for rep in range(reps):
            for it in items:
                s = await step(http, url, fresh[it["id"], rep], it["goal"], it["history"], system=SYSTEM)
                rows.append({"id": it["id"], "rep": rep, "line": s.line, "raw": s.raw, "ok": judge(it["expect"], s.line),
                             "ttft_ms": round(s.ttft_ms, 1), "total_ms": round(s.total_ms, 1),
                             "decode_ms": round(s.total_ms - s.ttft_ms, 1), "prompt_tokens": s.prompt_tokens,
                             "completion_tokens": s.completion_tokens,
                             "jpeg_kb": round(len(images[it["image"]]) / 1024)})
    first = [r for r in rows if r["rep"] == 0]
    return {
        "items": len(items), "reps": reps,
        "accuracy": round(sum(r["ok"] for r in first) / len(first), 3),
        "accuracy_all_reps": round(sum(r["ok"] for r in rows) / len(rows), 3),
        **{f"{k}_p50": pct([r[k] for r in rows], .5) for k in ("ttft_ms", "decode_ms", "total_ms")},
        **{f"{k}_p95": pct([r[k] for r in rows], .95) for k in ("ttft_ms", "decode_ms", "total_ms")},
        "completion_tokens_p50": pct([r["completion_tokens"] for r in rows], .5),
        "prompt_tokens_p50": pct([r["prompt_tokens"] for r in rows], .5),
        "rows": rows,
    }


async def ping(url: str, n: int = 10) -> dict:
    async with aiohttp.ClientSession() as http:
        ts = []
        for _ in range(n):
            t = time.time()
            async with http.get(f"{url}/health") as r:
                await r.read()
            ts.append(1000 * (time.time() - t))
    return {"health_rtt_ms_p50": pct(ts[1:], .5), "health_rtt_ms_min": round(min(ts[1:]), 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("name")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--items", default="out/fast/grounding")
    ap.add_argument("--scale", type=float, default=1.0, help="resize screenshots by this factor before sending")
    args = ap.parse_args()
    out = {"url": args.url, "where": "mac", **asyncio.run(ping(args.url)),
           "scale": args.scale, **asyncio.run(run(args.url.rstrip("/"), Path(args.items), args.reps, args.scale))}
    path = Path("out/fast/vlm") / f"{args.name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, indent=1))


if __name__ == "__main__":
    main()
