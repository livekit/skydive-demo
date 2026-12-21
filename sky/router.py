"""The fast path's router: a tiny classifier on the user's words, distilled from Flash's own decisions in the
logs (scripts/train_router.py), so a key, a one-step click or a stop starts without waiting ~0.6 s for Flash.

    KEY     a single key the words name ("Left.", "Press enter.")  -> pressed at once
    HOLO    one on-screen step said in so many words ("Click new game.", "Close the window.") -> the executor
    STOP    the work on the screen should stop ("Okay, stop drawing.")
    IGNORE  not for Sky (a podcast, words to someone else)
    BRAIN   everything else: Flash decides, as before
"""

from __future__ import annotations

import re
import zlib
from pathlib import Path

import numpy as np

from . import grammar

CLASSES = ("BRAIN", "KEY", "HOLO", "STOP", "IGNORE")
DIM = 1 << 13
WEIGHTS = Path(__file__).with_name("router.npz")

KEYS = {"left": "left", "right": "right", "up": "up", "down": "down", "enter": "enter", "return": "enter",
        "escape": "escape", "esc": "escape", "tab": "tab", "space": "space", "spacebar": "space",
        "space bar": "space", "page up": "pageup", "page down": "pagedown", "home": "home", "end": "end",
        "backspace": "backspace"}
_AROUND = set("okay ok now please press hit the key arrow go move and then sky just".split())


def key(text: str) -> str | None:
    """The one key the words name, with only fillers around it: "Left." -> left, "Hit enter." -> enter. "Right?" asks."""
    if text.rstrip().endswith("?"):
        return None
    return KEYS.get(" ".join(w for w in grammar.normalize(text).split() if w not in _AROUND))


def single_step(text: str) -> bool:
    """One explicit interface command with a short target, not a continuation or a choice."""
    command = re.sub(r"^(?:(?:okay|ok|no|now|please|sky|just|can you|could you)[.,! ]+)+", "", text.lower().strip())
    verbs = r"click|tap|select|choose|open|close|dismiss|expand|collapse|switch|scroll|press|go"
    match = re.fullmatch(rf"(?:{verbs}) ([\w-]+(?: [\w-]+){{0,5}})[.!?]?", command)
    if not match:
        return False
    target = match[1]
    if command.startswith("go "):
        return target in ("back", "forward")
    return not re.search(rf"\b({verbs}|and|or|then|also|after|before|every|until|twice|times|to|"
                         r"write|type|enter|fill|paste|send|submit|draft|compose|create|make|reply|post|add|"
                         r"save|delete|edit|rename|share|search|find|copy|move|insert|generate)\b", target)


def features(text: str) -> np.ndarray:
    t = text.lower()
    words = re.findall(r"[a-z0-9']+", t)
    toks = ["<s>", *words, "</s>"]
    s = f" {' '.join(words)} "
    feats = ([f"w:{w}" for w in words] + [f"b:{a} {b}" for a, b in zip(toks, toks[1:])]
             + [f"c:{s[i:i + n]}" for n in (3, 4, 5) for i in range(len(s) - n + 1)]
             + [f"n:{min(len(words), 12)}", f"s:{min(len(re.findall(r'[.!?]+', t)), 4)}", f"q:{t.rstrip()[-1:] == '?'}",
                f"k:{key(text) is not None}"])
    return np.unique([zlib.crc32(f.encode()) % DIM for f in feats])


class Router:
    def __init__(self, path: Path = WEIGHTS) -> None:
        z = np.load(path)
        self.w, self.b = z["w"].astype(np.float32), z["b"].astype(np.float32)
        self.min_p = dict(zip(CLASSES, z["min_p"].tolist()))  # below it, a class goes to Flash

    def __call__(self, text: str) -> tuple[str, float, bool]:
        """The class, its probability, and whether it is sure enough to take the words away from Flash."""
        idx = features(text)
        z = self.w[idx].sum(0) / np.sqrt(len(idx)) + self.b
        p = np.exp(z - z.max())
        p /= p.sum()
        i = int(p.argmax())
        kind = CLASSES[i]
        sure = kind != "BRAIN" and p[i] >= self.min_p[kind] and (kind != "KEY" or key(text) is not None)
        return kind, float(p[i]), bool(sure)
