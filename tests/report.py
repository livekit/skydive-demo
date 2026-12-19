"""Turn run logs into the latency table and task verdicts.

    python -m tests.report out/runs          → prints markdown, writes out/runs/summary.json

Speech end is the moment the last sample of a scripted utterance left the computer's mic
(client log), so every latency here starts from what the user would experience. The model
route is anything Gemini decided: its own act, or the fast executor it handed steps to (do).
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def load(p: Path) -> list[dict]:
    return [json.loads(line) for line in p.open()] if p.exists() else []


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 0)


def main(root: str) -> None:
    runs = sorted(p for p in Path(root).iterdir() if (p / "verdict.json").exists())
    verdicts: dict[str, list[bool]] = {}
    speech_to_action = {"instant": [], "model": []}
    by_fast = 0  # model-route runs whose first action came from the executor
    split = {src: {"capture_to_ready_ms": [], "ready_to_start_ms": [], "execution_ms": []} for src in ("model", "fast")}
    stop_to_block = []
    reaction = {t: {"change_to_action_ms": [], "change_to_mousedown_ms": [], "reactions": 0, "missed": 0, "misclicks": 0}
                for t in ("t7", "t7s")}
    checks = {"t4": [], "t5": [], "t8": []}  # per run: what each strict verdict looked at
    for run in runs:
        v = json.loads((run / "verdict.json").read_text())
        verdicts.setdefault(v["task"], []).append(v.get("ok", False))
        ev = load(run / "client.jsonl")
        starts = [e["ts"] for e in ev if e["kind"] == "speech_start"]
        ends = [e["ts"] for e in ev if e["kind"] == "speech_end"]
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
        for e in ev:
            if e["kind"] == "cmd_done" and src.get(e["cmd_id"]) in split and e["status"] == "ok":
                for k in split[src[e["cmd_id"]]]:
                    split[src[e["cmd_id"]]][k].append(e["timing"][k])
        if v["task"] in reaction and "reactions" in v:
            r = reaction[v["task"]]
            for k in ("change_to_action_ms", "change_to_mousedown_ms"):
                r[k] += v[k]
            for k in ("reactions", "missed", "misclicks"):
                r[k] += v[k]
        if v["task"] == "t4" and "mid_task" in v:
            checks["t4"].append(f"mid-task {v['mid_task']}, old-plan steps after {len(v['old_plan_after'])}, "
                                f"new plan decided {v['new_plan_decided_s']} s after")
        if v["task"] == "t5" and "violations" in v:
            checks["t5"].append(f"actions after takeover {v['violations']}, agent held {v.get('held')}, "
                                f"refused by agent {v.get('refused_by_agent')}, by computer {v['nacks']}")
        if v["task"] == "t8" and "stopped_ms" in v:
            checks["t8"].append(f"mid-task {v['mid_task']}, speech end → stopped {v['stopped_ms']} ms, "
                                f"actions after {len(v['actions_after_stop'])}")
        if "in_flight_finished_ms" in v and v["task"] == "t6":
            # blocked once the client has registered the Esc and the line it interrupted is over
            stop_to_block.append(max(v["in_flight_finished_ms"], v["input_registered_ms"] or 0))

    lines = ["| Task | Passed |", "| --- | --- |"]
    for t, oks in sorted(verdicts.items()):
        lines.append(f"| {t} | {sum(oks)}/{len(oks)} |")
    lines += ["", "| Latency (ms) | p50 | p95 | n |", "| --- | --- | --- | --- |"]
    for k, xs in speech_to_action.items():
        lines.append(f"| speech end → first {k} action | {pct(xs, .5)} | {pct(xs, .95)} | {len(xs)} |")
    lines.append(f"| (of which the first action came from the executor) | | | {by_fast} |")
    for source, parts in split.items():
        for k, xs in parts.items():
            lines.append(f"| {source} command {k} | {pct(xs, .5)} | {pct(xs, .95)} | {len(xs)} |")
    lines.append(f"| Esc×2 → executor blocked | {pct(stop_to_block, .5)} | {pct(stop_to_block, .95)} | {len(stop_to_block)} |")
    rows = [(t, r) for t, r in reaction.items() if r["reactions"] + r["missed"]]
    if rows:
        lines += ["", "Screen change → action start, bars p50 ≤ 200, p95 ≤ 300, max ≤ 300 ms, ≥ 95% clicked, 0 misclicks:", "",
                  "| Task | p50 | p95 | max | to mousedown p50 / max | clicked | misclicks |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        for t, r in rows:
            xs, md, n = r["change_to_action_ms"], r["change_to_mousedown_ms"], r["reactions"] + r["missed"]
            lines.append(f"| {t} | {pct(xs, .5)} | {pct(xs, .95)} | {max(xs, default=None)} | {pct(md, .5)} / "
                         f"{max(md, default=None)} | {r['reactions']}/{n} ({r['reactions'] / n:.1%}) | {r['misclicks']} |")
    for t, rs in checks.items():
        if rs:
            lines += ["", f"{t}:"] + [f"- {x}" for x in rs]
    print("\n".join(lines))
    summary = {"verdicts": verdicts, "speech_to_action": speech_to_action, "split": split,
               "stop_to_block": stop_to_block, "reaction": reaction, "checks": checks, "model_route_first_by_fast": by_fast,
               "medians": {k: statistics.median(v) for k, v in speech_to_action.items() if v}}
    (Path(root) / "summary.json").write_text(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out/runs")
