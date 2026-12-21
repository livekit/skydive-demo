"""Trains sky/router.npz from Flash's own decisions in the agent logs and prints how well it does.

    python scripts/train_router.py [--root ~/Desktop/livekit/skydive-demo] [--out sky/router.npz]

Each example is the user's words a decision was made on once they were done speaking, labeled by what Flash did:
one key the words name -> KEY, one other on-screen step -> HOLO, stop -> STOP, ignore -> IGNORE, anything else
(several steps, typing, a line of text, drawing, a hand-off, wait) -> BRAIN. A room is never split between
training and test, and a second report scores each task with a model that never saw it.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time
import zlib
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sky import grammar, router  # noqa: E402

CLASSES = router.CLASSES
TARGET = 0.97  # routed precision each class's threshold is set for, on tasks the model never saw
# Steps the executor cannot take from the user's words: it clicks, types, scrolls and presses keys.
NOT_HOLO = ("type", "drag", "launch", "wait", "fill", "enter", "write", "find", "play")


def examples(root: str) -> list[dict]:
    files = sorted(glob.glob(f"{root}/out/agent/*.jsonl")) + sorted(glob.glob(f"{root}/out/repro/runs/*/agent.jsonl"))
    seen, out = set(), {}
    for f in files:
        room, early, tried = os.path.basename(f)[:-6], [], None
        for line in open(f, errors="replace"):
            if '"agent_ready"' in line:
                room = json.loads(line)["room"]
            elif '"cmd_sent"' in line and tried:
                if '"source": "model"' in line and json.loads(line)["ts"] - tried[0] < 1:
                    early.append(tried)
                tried = None
            if '"brain_decision"' not in line:
                continue
            e = json.loads(line)
            d, heard = e["decision"], e["heard"]
            if (e["ts"], e["seq"]) in seen or not heard.strip():
                continue
            seen.add((e["ts"], e["seq"]))
            said = grammar.normalize(heard).split()
            if e["why"] == "interim" and d.get("kind") == "act":
                tried = (e["ts"], said)
            if e["why"] != "final" or not e["complete"]:
                continue
            # A step ran on the first words already ("open play2048.co" on "Go to two thousand forty eight and"):
            # Flash's one step now is the rest of a longer request.
            first = any(e["ts"] - ts < 15 and said[:len(w)] == w and len(w) < len(said) for ts, w in early)
            out.setdefault((room, heard), {"room": room, "task": re.sub(r"-\d+$", "", room), "heard": heard,
                                           "early": first, "label": "BRAIN" if first else label(d, heard),
                                           "decision": d})
    return list(out.values())


def label(d: dict, heard: str) -> str:
    kind = d.get("kind")
    if kind in ("stop", "ignore"):
        return kind.upper()
    if kind == "act":
        steps = [s.strip() for s in d.get("lines") or [] if s.strip()]
    elif kind == "do" and not d.get("until_stopped"):
        steps = [s for s in re.split(r",\s*(?:and\s+|then\s+)?|\s+(?:and|then)\s+|;\s*|\.\s+", d.get("goal") or "")
                 if s.strip(" .")]
    else:
        return "BRAIN"
    # Flash pressed the key the words name, after any it pressed again for words of the turn a step had not run yet
    # ("Up. Right," -> up, right: the router closes each word on its own, so "Right." is right).
    if (said := router.key(heard)) and steps and router.key(steps[-1]) == said:
        return "KEY"
    if len(steps) != 1:
        return "BRAIN"
    return "BRAIN" if steps[0].lower().startswith(NOT_HOLO) else "HOLO"


def matrix(texts: list[str]) -> np.ndarray:
    x = np.zeros((len(texts), router.DIM), np.float32)
    for i, t in enumerate(texts):
        idx = router.features(t)
        x[i, idx] = 1 / np.sqrt(len(idx))
    return x


def train(x, y, text, steps: int = 300, l2: float = 1e-4, lr: float = 0.05) -> tuple:
    """Softmax regression, full batch, Adam; classes weighted by 1/sqrt(count) so a rare one is not drowned out.
    The same words with the same label are one row weighted by how often they came."""
    k = len(CLASSES)
    count = np.bincount(y, minlength=k) + 1
    _, first, times = np.unique(text * k + y, return_index=True, return_counts=True)
    x, y = x[first], y[first]
    cw = (1 / np.sqrt(count))[y] * times
    cw /= cw.mean()
    onehot = np.eye(k, dtype=np.float32)[y]
    w, b = np.zeros((x.shape[1], k), np.float32), np.zeros(k, np.float32)
    m = [np.zeros_like(w), np.zeros_like(b)]
    v = [np.zeros_like(w), np.zeros_like(b)]
    for t in range(1, steps + 1):
        z = x @ w + b
        p = np.exp(z - z.max(1, keepdims=True))
        p /= p.sum(1, keepdims=True)
        g = (p - onehot) * cw[:, None] / len(y)
        grads = [x.T @ g + l2 * w, g.sum(0)]
        for i, (param, grad) in enumerate(zip((w, b), grads)):
            m[i] = 0.9 * m[i] + 0.1 * grad
            v[i] = 0.999 * v[i] + 0.001 * grad ** 2
            param -= lr * (m[i] / (1 - 0.9 ** t)) / (np.sqrt(v[i] / (1 - 0.999 ** t)) + 1e-8)
    return w, b


def predict(w, b, x) -> np.ndarray:
    z = x @ w + b
    p = np.exp(z - z.max(1, keepdims=True))
    return p / p.sum(1, keepdims=True)


def held_out(x, y, text, groups) -> np.ndarray:
    """Each group's probabilities from a model trained on the other groups."""
    p = np.zeros((len(y), len(CLASSES)), np.float32)
    for g in sorted(set(groups)):
        out = groups == g
        p[out] = predict(*train(x[~out], y[~out], text[~out]), x[out])
    return p


def thresholds(p: np.ndarray, y: np.ndarray, keyed: np.ndarray) -> np.ndarray:
    """Per class, the lowest probability above which >= TARGET of what it takes was that class (1.01: never)."""
    pred = p.argmax(1)
    out = np.full(len(CLASSES), 1.01, np.float32)
    for k in range(1, len(CLASSES)):
        mine = (pred == k) & (keyed if CLASSES[k] == "KEY" else True)
        for t in sorted(set(np.round(p[mine, k], 3)) | {0.5}):
            sel = mine & (p[:, k] >= max(t, 0.5))
            if sel.sum() >= 3 and (y[sel] == k).mean() >= TARGET:
                out[k] = max(t, 0.5)
                break
    return out


def report(name: str, p, y, keyed, early, min_p) -> list[int]:
    """What the brain would route: a sure class, a key only when the words name one, and nothing while a step Flash
    started from the first words runs (TextBrain.early)."""
    pred = p.argmax(1)
    routed = ((pred > 0) & (p[np.arange(len(y)), pred] >= min_p[pred]) & ((pred != CLASSES.index("KEY")) | keyed)
              & ~early)
    print(f"\n{name}: {len(y)} utterances, routed away from Flash {routed.sum()} ({routed.mean():.0%} coverage), "
          f"of which match Flash {(y[routed] == pred[routed]).mean() if routed.any() else float('nan'):.1%}")
    print(f"  {'class':7s} {'Flash did':>9s} {'routed':>7s} {'right':>6s} {'precision':>9s} {'recall':>7s}")
    for k, c in enumerate(CLASSES[1:], 1):
        r = routed & (pred == k)
        right = (r & (y == k)).sum()
        precision = right / r.sum() if r.any() else float("nan")
        print(f"  {c:7s} {(y == k).sum():9d} {r.sum():7d} {right:6d} {precision:9.1%} "
              f"{right / max(1, (y == k).sum()):7.1%}")
    return list(np.flatnonzero(routed & (y != pred)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.getcwd(), help="checkout whose out/ holds the agent logs")
    ap.add_argument("--out", default=str(router.WEIGHTS))
    a = ap.parse_args()
    ex = examples(a.root)
    texts = [e["heard"] for e in ex]
    y = np.array([CLASSES.index(e["label"]) for e in ex])
    rooms, tasks = np.array([e["room"] for e in ex]), np.array([e["task"] for e in ex])
    keyed = np.array([router.key(t) is not None for t in texts])
    early = np.array([e["early"] for e in ex])
    text = np.unique(texts, return_inverse=True)[1]
    x = matrix(texts)
    print(f"{len(ex)} utterances from {len(set(rooms))} rooms, {len(set(tasks))} tasks; "
          f"labels {dict(Counter(e['label'] for e in ex))}")

    fold = np.array([zlib.crc32(r.encode()) % 5 for r in rooms])
    test = fold == 0  # a fifth of the rooms; thresholds from the other four, each scored by a model of the rest

    def wrong(i, e):
        d = e["decision"]
        did = json.dumps(d.get("lines") or d.get("goal") or "")[:60]
        print(f"    wrong: {e['heard'][:70]!r} Flash: {CLASSES[y[i]]} {did}")

    min_p = thresholds(held_out(x[~test], y[~test], text[~test], fold[~test]), y[~test], keyed[~test])
    w, b = train(x[~test], y[~test], text[~test])
    idx = np.flatnonzero(test)
    for i in report("Held-out rooms (trained on the other rooms)", predict(w, b, x[test]), y[test], keyed[test],
                    early[test], min_p):
        wrong(idx[i], ex[idx[i]])

    min_p = thresholds(held_out(x, y, text, fold), y, keyed)  # what ships
    for i in report("Held-out tasks, shipped thresholds (each task scored by a model trained on all other tasks)",
                    held_out(x, y, text, tasks), y, keyed, early, min_p)[:20]:
        wrong(i, ex[i])

    w, b = train(x, y, text)
    np.savez_compressed(a.out, w=w.astype(np.float16), b=b, min_p=min_p)
    r = router.Router(Path(a.out))
    t0 = time.perf_counter()
    for t in texts:
        r(t)
    print(f"\nthresholds {dict(zip(CLASSES, min_p.round(3).tolist()))}; "
          f"saved {a.out} ({os.path.getsize(a.out) // 1024} KB); "
          f"inference {1000 * (time.perf_counter() - t0) / len(texts):.2f} ms per utterance")


if __name__ == "__main__":
    main()
