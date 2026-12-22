"""Offline R5: python3 score.py OUT/A OUT/B OUT/C > scores.json"""
import argparse
import json
import random
from collections import Counter
from itertools import combinations
from pathlib import Path
from statistics import median


SCENES = "S0 S1 S2 S3 S5 S7 S8 S8b E1 E2".split()
GEMINI = "gemini-3.5-flash-lite"
MODELS = {
    "A": ("direct", GEMINI, GEMINI),
    "B": ("gateway", "google/" + GEMINI, GEMINI),
    "C": ("gateway", "google/gemma-4-31b-it", "livekit/gemma-4-31b-it"),
}


def score_scene(path, arm, scene, mode):
    verdict = json.loads((path / "verdict.json").read_text())
    if verdict["scene"] != scene or verdict["mode"] != "browser":
        raise ValueError("wrong scene or mode")
    events = [json.loads(line) for line in (path / "agent.jsonl").read_text().splitlines() if line.strip()]
    counts = Counter(e["kind"] for e in events)
    requested = MODELS[arm][1]
    stt = "direct:nova-3" if arm == "A" else "inference:deepgram/nova-3"
    brain = ("direct:" if arm == "A" else "inference:") + requested
    if not counts["agent_ready"]:
        raise ValueError("missing route config")
    decisions, finalize, tokens = [], [], []
    quiet = None
    needed = counts["text_model_ready"] + counts["brain_decision"]
    for e in events:
        kind = e["kind"]
        if kind == "agent_ready":
            routes = e["routes"]
            if routes.get("stt") != stt or routes.get("brain") != brain:
                raise ValueError("wrong STT or brain config")
            if any(routes.get(k) != "unavailable" for k in ("executor", "repeat")):
                raise ValueError("unexpected executor config")
        elif kind in ("fast_attached", "fast_step", "fast_locate"):
            raise ValueError("unexpected executor activity")
        elif kind == "inference_stt" and (arm == "A" or e.get("model") != "deepgram/nova-3"):
            raise ValueError("unexpected STT route or model")
        elif kind == "model_response":
            for field, expected in zip(("route", "requested", "served"), MODELS[arm]):
                if arm == "C" and field == "served" and mode != "strict":
                    if mode == "hosted" and not (e.get("deployment") or "").startswith("livekit/livekit_gemma_"):
                        raise ValueError("unverified hosting")
                    if e.get(field) == "google/gemma-4-31B-it":
                        continue
                if e.get(field) != expected:
                    raise ValueError(f"wrong or missing model_response.{field}")
        elif kind == "brain_decision":
            needed += e.get("path") == "list_then_image"
            decisions.append(e["ms"])
            usage = e.get("decision", {}).get("usage")
            if usage:
                tokens.append(usage[0])
        elif kind == "mic_quiet":
            # The audio pump calls finalize immediately after logging mic_quiet.
            quiet = e["ts"]
        elif kind == "mic_loud":
            quiet = None
        elif kind == "stt" and e["final"] and quiet is not None:
            finalize.append(round(1000 * (e["ts"] - quiet), 3))
            quiet = None
    if counts["model_response"] < max(1, needed, counts["text_model_inference"]):
        raise ValueError("missing model response evidence")
    lines = json.loads((path / "numbers.json").read_text())["lines"]
    requests = [line["first_action_s"] for line in lines if line["request"]]
    bars = verdict.get("bars", {})
    visible = [r["s"] for k, v in bars.items() if k.startswith("latency:") for r in v["value"]["requests"]]
    task = [v["ok"] for k, v in bars.items() if not k.startswith(("latency:", "speech end → first action"))]
    return {
        "path": str(path),
        "task_pass": not verdict.get("error") and bool(task) and all(task),
        "verdict_pass": verdict.get("ok") is True,
        "requests": len(requests),
        "visible_requests": len(visible),
        "visible_ms": [round(1000 * t) for t in visible if t is not None],
        "first_ms": [round(1000 * t) for t in requests if t is not None],
        "quiet_to_final_ms": finalize,
        "brain_ms": decisions,
        "decision_prompt_tokens": tokens,
        "responses": counts["model_response"],
        "served_ids": Counter(e.get("served") for e in events if e["kind"] == "model_response"),
        "deployments": Counter(e.get("deployment") or "unknown" for e in events if e["kind"] == "model_response"),
        "brain_errors": counts["brain_error"],
        "stt_errors": counts["stt_failed"],
        "reported": {k: v.get("value") for k, v in bars.items() if k in (
            "clicks per minute (reported)", "≥ 2 arrows/s over 40 s", "board scored")},
    }


def load(root, mode):
    kept, dropped = {}, {}
    for run in ("run1", "run2", "run3"):
        for scene in SCENES:
            key = f"{run}/{scene}"
            if (root / "run20").exists():
                all_paths = sorted(root.glob("run*/" + scene + "-*"), key=lambda d: d.name)
                assert len(all_paths) == 3
                paths = [all_paths[int(run[-1]) - 1]]
            else:
                paths = [d for d in (root / run).glob(scene + "-*") if d.is_dir()]
            if len(paths) != 1:
                dropped[key] = f"{len(paths)} scene directories"
                continue
            try:
                kept[key] = score_scene(paths[0], root.name, scene, mode)
            except FileNotFoundError as e:
                dropped[key] = "missing " + Path(e.filename).name
            except (ValueError, KeyError, TypeError) as e:
                dropped[key] = str(e)
    return kept, dropped


def percentile(values, p):
    if not values:
        return None
    xs = sorted(values)
    x = (len(xs) - 1) * p
    i = int(x)
    return round(xs[i] + (x - i) * (xs[min(i + 1, len(xs) - 1)] - xs[i]), 3)


def summary(rows):
    n = sum(row["requests"] for row in rows)
    answered = sum(len(row["first_ms"]) for row in rows)
    out = dict(scenes=len(rows), requests=n, answered=answered,
               coverage_pct=round(100 * answered / n, 4) if n else None)
    for k in ("task_pass", "verdict_pass", "responses", "brain_errors", "stt_errors", "visible_requests"):
        out[k] = sum(row[k] for row in rows)
    for k in ("first_ms", "visible_ms", "quiet_to_final_ms", "brain_ms", "decision_prompt_tokens"):
        values = [v for row in rows for v in row[k] if v is not None]
        out[k] = dict(n=len(values), p50=percentile(values, .5), p90=percentile(values, .9))
    return out


def compare(base, other):
    keys = sorted(base.keys() & other.keys())
    left, right = [summary([arm[k] for k in keys]) for arm in (base, other)]
    result = dict(matched=len(keys), baseline=left, candidate=right,
                  task_pass_delta=right["task_pass"] - left["task_pass"],
                  verdict_pass_delta=right["verdict_pass"] - left["verdict_pass"])
    if left["requests"] and right["requests"]:
        result["coverage_delta_pp"] = round(right["coverage_pct"] - left["coverage_pct"], 4)
    if not left["answered"] or not right["answered"]:
        return result
    rng = random.Random(59)
    diffs = []
    for _ in range(10000):
        sample = rng.choices(keys, k=len(keys))
        a, b = [[ms for key in sample for ms in arm[key]["first_ms"]] for arm in (base, other)]
        if a and b:
            diffs.append(median(b) - median(a))
    result.update(
        p50_delta_ms=right["first_ms"]["p50"] - left["first_ms"]["p50"],
        p50_delta_ci95_ms=[percentile(diffs, p) for p in (.025, .975)],
        valid_bootstraps=len(diffs),
        p90_delta_ms=round(right["first_ms"]["p90"] - left["first_ms"]["p90"], 3),
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arms", nargs="+", type=Path)
    parser.add_argument("--mode", choices=["strict","hosted","model"], default="strict")
    args = parser.parse_args()
    arms, scores = {}, {}
    for root in args.arms:
        arm = root.name
        if not root.is_dir() or arm not in MODELS or arm in arms:
            parser.error(f"expected distinct existing A/B/C directories: {root}")
        rows, dropped = load(root, args.mode)
        arms[arm] = rows
        route, requested, served = MODELS[arm]
        scores[arm] = dict(route=route, requested=requested, mode=args.mode,
                           executor="unavailable", summary=summary(rows.values()),
                           dropped_count=len(dropped), dropped=dropped, scenes=rows)
    pairs = {f"{b}-{a}": compare(arms[a], arms[b]) for a, b in combinations(sorted(arms), 2)}
    print(json.dumps(dict(comparisons=pairs, arms=scores), indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
