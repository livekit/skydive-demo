"""Add up run verdicts into bars, and the latency table.

    python -m tests.report out/runs    → prints every bar with pass or fail, writes out/runs/summary.json,
                                          exits 1 when any bar fails

Each run's verdict lists its bars (tests/run_task.py): "every run" bars must hold in each run,
"2 of 3 runs" bars in at least two thirds of them, "p95 over runs" bars on the 95th percentile.
Speech end is the last audible sound of a scripted utterance, not the end of its WAV, so every
latency starts where the user hears the end of their own words. The model route is anything
Gemini decided: its own act, or the fast executor it handed steps to (do).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from tests.run_task import EVERY, MOST, P95, REACTIONS, STOP_BAR_MS, load, speech_ends


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 0)


def short(x) -> str:
    s = json.dumps(x, default=str) if not isinstance(x, str) else x
    return s if len(s) <= 60 else s[:57] + "..."


def main(root: str) -> int:
    runs = sorted(p for p in Path(root).iterdir() if (p / "verdict.json").exists())
    tasks: dict[str, list[dict]] = {}
    speech_to_action = {"instant": [], "model": []}
    by_fast = 0  # model-route runs whose first action came from the executor
    early: dict[str, list[bool]] = {}  # per task: the first model action started before the request's speech end
    split = {src: {"capture_to_ready_ms": [], "ready_to_start_ms": [], "execution_ms": []} for src in ("model", "fast")}
    esc_to_block = []
    t7_rows, click_rows = [], []
    for run in runs:
        v = json.loads((run / "verdict.json").read_text())
        tasks.setdefault(v["task"], []).append(v)
        ev = load(run / "client.jsonl")
        starts = [e["ts"] for e in ev if e["kind"] == "speech_start"]
        ends = v.get("speech_ends") or speech_ends(ev)
        src = {e["cmd_id"]: e.get("source") for e in ev if e["kind"] == "cmd_recv"}
        recv = {e["cmd_id"]: e["ts"] for e in ev if e["kind"] == "cmd_recv"}
        actions = [e for e in ev if e["kind"] == "action"]
        for k, (s0, end) in enumerate(zip(starts, ends)):
            # Utterance k owns commands received after it began and before the next one began;
            # a negative latency means the agent acted before the user finished speaking.
            s1 = starts[k + 1] if k + 1 < len(starts) else float("inf")
            mine = [a for a in actions if s0 < recv.get(a["cmd_id"], 0) < s1]
            for kind in ("instant", "model"):
                # After the first request, the next model command may still belong to the old
                # one (T4's correction), so the model route is timed on a run's first utterance.
                if kind == "model" and k > 0:
                    continue
                first = [a for a in mine if (src.get(a["cmd_id"]) in ("model", "fast") if kind == "model"
                                             else src.get(a["cmd_id"]) == kind)]
                if first:
                    speech_to_action[kind].append(1000 * (first[0]["start"] - end))
                    by_fast += kind == "model" and src.get(first[0]["cmd_id"]) == "fast"
                    if kind == "model":
                        early.setdefault(v["task"], []).append(first[0]["start"] < end)
        for e in ev:
            if e["kind"] == "cmd_done" and src.get(e["cmd_id"]) in split and e["status"] == "ok":
                for k in split[src[e["cmd_id"]]]:
                    split[src[e["cmd_id"]]][k].append(e["timing"][k])
        if v["task"] == "t6" and "bars" in v:
            # blocked once the computer has its own stop (the second Esc) and the line it cut off is over
            esc_to_block.append(math.inf if v.get("esc_blocked_ms") is None else v["esc_blocked_ms"])
        if v["task"] in REACTIONS and "reactions" in v:
            n = v["reactions"] + v["missed"]
            t7_rows.append(f"| {run.name} | {'yes' if v['ok'] else 'no'} | {v['p50_ms']} / {v['p95_ms']} / {v['max_ms']} | "
                           f"{v.get('start_p50_ms')} / {v.get('start_p95_ms')} / {v.get('start_max_ms')} | "
                           f"{v['reactions']}/{n} ({v['clicked']:.1%}) | {v['misclicks']} |")
        if c := v.get("click_lines"):
            wrong = v["wrong_clicks"] if "wrong_clicks" in v else v["other_icons"]
            click_rows.append(f"| {run.name} | {'yes' if v['goal'] else 'no'} | {len(wrong)} | {c['point']} | {c.get('id', 0)} | {c['label']} | {c['other']} | "
                              f"{c['not_found']} | {c['refused']} | {', '.join(f'{k} {n}' for k, n in sorted(c['by'].items()))} |")

    rows = []  # (task, bar, rule, value, pass)
    for task, vs in sorted(tasks.items()):
        if errors := [v["error"] for v in vs if "error" in v]:
            rows.append((task, "runs finished", EVERY, f"{len(errors)} of {len(vs)} crashed: {short(errors[0])}", False))
        judged = [v for v in vs if "bars" in v]
        names = list(dict.fromkeys(b["bar"] for v in judged for b in v["bars"]))
        for name in names:
            bs = [b for v in judged for b in v["bars"] if b["bar"] == name]
            rule = bs[0]["rule"]
            n_ok = sum(b["ok"] for b in bs)
            if rule == P95:
                xs = [b["value"] if b["value"] is not None else math.inf for b in bs]
                p = pct(xs, .95)
                rows.append((task, f"{name}, p95 < {bs[0]['limit']}", rule,
                             f"p95 {p}, runs {short([b['value'] for b in bs])}", p < bs[0]["limit"]))
            elif rule == MOST:
                need = math.ceil(2 * len(bs) / 3)
                rows.append((task, name, rule, f"{n_ok}/{len(bs)} runs" + (
                    "" if n_ok == len(bs) else f"; failed: {short([b['value'] for b in bs if not b['ok']])}"), n_ok >= need))
            else:
                rows.append((task, name, rule, f"{n_ok}/{len(bs)} runs" + (
                    "" if n_ok == len(bs) else f"; failed: {short([b['value'] for b in bs if not b['ok']])}"), n_ok == len(bs)))
    for kind, bar_ms in (("instant", 500), ("model", 2000)):
        if xs := speech_to_action[kind]:
            p = pct(xs, .5)
            rows.append(("all", f"speech end → first {kind} action, p50 < {bar_ms} ms", "p50 over runs", f"p50 {p}, n {len(xs)}", p < bar_ms))
    if esc_to_block:
        p = pct(esc_to_block, .95)
        rows.append(("t6", f"Esc×2 → executor blocked, p95 < {STOP_BAR_MS} ms", P95, f"p95 {p}, n {len(esc_to_block)}", p < STOP_BAR_MS))

    lines = ["| Task | Bar | Rule | Value | Pass |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {t} | {b} | {r} | {val} | {'pass' if ok else 'FAIL'} |" for t, b, r, val, ok in rows]
    lines += ["", "| Latency (ms), from the last audible sound | p50 | p95 | n |", "| --- | --- | --- | --- |"]
    for k, xs in speech_to_action.items():
        lines.append(f"| speech end → first {k} action | {pct(xs, .5)} | {pct(xs, .95)} | {len(xs)} |")
    lines.append(f"| (of which the first action came from the executor) | | | {by_fast} |")
    lines.append("| (runs whose first model action started before the speech end) | | | "
                 + ", ".join(f"{t} {sum(xs)}/{len(xs)}" for t, xs in sorted(early.items())) + " |")
    for source, parts in split.items():
        for k, xs in parts.items():
            lines.append(f"| {source} command {k} | {pct(xs, .5)} | {pct(xs, .95)} | {len(xs)} |")
    if t7_rows:
        lines += ["", "T7/T7s per run, bars p50 ≤ 200, p95 ≤ 300, max ≤ 300 ms (paint → mousedown), ≥ 95% clicked, 0 misclicks:", "",
                  "| Run | Pass | paint → mousedown p50 / p95 / max | paint → click start p50 / p95 / max | clicked | misclicks |",
                  "| --- | --- | --- | --- | --- | --- |"] + t7_rows
    if click_rows:
        lines += ["", "Clicks per run. Wrong: tcal's wrong clicks, ticon's clicks on another icon (the page's own log). "
                  "Who: model is Gemini's act, fast the executor.", "",
                  "| Run | Goal | Wrong | By point | By id | By label | Other | Label not found | Refused | Who |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"] + click_rows
    failed = [r for r in rows if not r[4]]
    lines += ["", f"{len(rows) - len(failed)} of {len(rows)} bars pass" + (f"; failing: {', '.join(f'{t} {b}' for t, b, *_ in failed)}"
                                                                         if failed else "")]
    print("\n".join(lines))
    summary = {"bars": [dict(zip(("task", "bar", "rule", "value", "pass"), r)) for r in rows],
               "speech_to_action": speech_to_action, "split": split, "esc_to_block": esc_to_block,
               "model_route_first_by_fast": by_fast}
    (Path(root) / "summary.json").write_text(json.dumps(summary, indent=1))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "out/runs"))
