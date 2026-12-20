"""Stills from a scene run's voice-page.webm at given seconds of the script, for the report next to OpenAI's.

    python -m tests.scene_stills out/repro/runs/S0-browser-073552-0 8.5 14 18 22 --out repro/ours
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright


async def stills(run: Path, at: list[float], out: Path) -> list[Path]:
    run = run.resolve()
    script = json.loads((run / "script.json").read_text())
    video = run / "voice-page.webm"
    # The recording starts when the voice page opens, a little before the join that script times count from.
    start = video.stat().st_birthtime if hasattr(video.stat(), "st_birthtime") else None
    offset = script["t0"] - start if start else 0.0
    out.mkdir(parents=True, exist_ok=True)
    saved = []
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        page = await b.new_page(viewport={"width": 1312, "height": 1120})
        html = run / "stills.html"  # a file page may load a file video; about:blank may not
        html.write_text('<body style="margin:0"><video id="v" src="voice-page.webm" muted style="width:100%"></video>')
        await page.goto(f"file://{html}")
        await page.wait_for_function("document.getElementById('v').readyState >= 1")
        for t in at:
            await page.evaluate(f"v => new Promise(r => {{ v.onseeked = r; v.currentTime = {max(0.0, t + offset)}; }})",
                                await page.query_selector("#v"))
            path = out / f"{run.name}_{t:05.1f}.png"
            await (await page.query_selector("#v")).screenshot(path=str(path))
            saved.append(path)
        await b.close()
    return saved


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("at", type=float, nargs="+", help="seconds from the script's start (script.json t0)")
    ap.add_argument("--out", type=Path, default=Path("repro/ours"))
    a = ap.parse_args()
    for p in asyncio.run(stills(a.run, a.at, a.out)):
        print(p)


if __name__ == "__main__":
    main()
