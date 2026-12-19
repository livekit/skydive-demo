"""Phrases that run without the model: matched on streaming transcripts, executed in ms."""

import re

STOP = "STOP"

_RULES: list[tuple[re.Pattern, list[str] | str]] = [
    (re.compile(r"(please )?(stop|stop stop|stop it|wait stop|停|停下|停下来|别动)"), STOP),
    (re.compile(r"(please )?scroll down( a bit| a little| more| again)?"), ["scroll down 1"]),
    (re.compile(r"(please )?scroll up( a bit| a little| more| again)?"), ["scroll up 1"]),
    (re.compile(r"(please )?(go )?back"), ["back"]),
    (re.compile(r"(please )?(go )?forward"), ["forward"]),
    (re.compile(r"(please )?(page down|next page)"), ["press pagedown"]),
    (re.compile(r"(please )?(page up|previous page)"), ["press pageup"]),
]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s一-鿿]", " ", text.lower())).strip()


def match(text: str) -> list[str] | str | None:
    t = normalize(text)
    for pat, action in _RULES:
        if pat.fullmatch(t):
            return action
    return None
