"""The end-of-turn model on the scene recordings' mic WAVs, paused as the agent pauses (100 ms quiet, again at
+RECHECK_S): how often it calls a request's end the end, and a pause inside a request too, and how long it takes.

    python scripts/eot_scenes.py out/repro/runs/S1-browser-*-0 out/repro/runs/S2-browser-*-0 ...
"""

from __future__ import annotations

import asyncio
import json
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sky.turn import RECHECK_S, TurnDetector  # noqa: E402


async def run(dirs: list[str]) -> None:
    d = TurnDetector()
    seen = {"end": [], "inside": []}
    ms = []
    for run_dir in dirs:
        w = wave.open(f"{run_dir}/mic.wav")
        rate = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)
        x = x[: len(x) // (rate // 16000) * (rate // 16000)].reshape(-1, rate // 16000).mean(1).astype(np.int16)
        ends = [line["audible"][1] for line in json.load(open(f"{run_dir}/script.json"))["lines"]]
        loud, quiet_since, waits = False, None, []
        for i in range(0, len(x) - 160, 160):
            t, pcm = i / 16000, x[i:i + 160]
            heard = np.abs(pcm).max() > 1000
            d.push(pcm, heard)
            if heard:
                loud, quiet_since, waits = True, None, [0.1, 0.1 + RECHECK_S]
                continue
            if not loud:
                continue
            quiet_since = quiet_since or t
            if waits and t - quiet_since >= waits[0]:
                wait = waits.pop(0)
                ended, p, took = await d.check()
                ms.append(took)
                if ended or not waits:
                    kind = "end" if min(abs(e - quiet_since) for e in ends) < 0.2 else "inside"
                    seen[kind].append(wait if ended else None)
                    waits = []
            if t - quiet_since > 0.5:
                loud = False
    for kind, got in seen.items():
        n = len(got)
        print(f"pauses at a request's {kind}: {n}; called ended at 0.1 s of quiet {sum(g == 0.1 for g in got) / n:.0%}, "
              f"by {0.1 + RECHECK_S:.1f} s {sum(g is not None for g in got) / n:.0%}")
    p50, p95 = np.percentile(ms, [50, 95])
    print(f"decision ms p50 {p50:.1f}, p95 {p95:.1f}, max {max(ms):.1f} ({len(ms)} calls)")


if __name__ == "__main__":
    asyncio.run(run(sys.argv[1:]))
