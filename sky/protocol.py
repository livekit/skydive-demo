"""Wire protocol between the agent and the computer client.

Agent -> computer RPC `computer.act`, payload:
    {"cmd_id": str, "lines": [str], "frame_ts": float, "ready_ts": float, "source": "model"|"fast"|"instant",
     "confirmed": bool}
  reply: {"cmd_id", "status": "ok"|"nack"|"needs_ok"|"error", "results": [str], "timing": {...}, "shown_ts"}
  `shown_ts`, when a command loaded a page: frames captured after it show the new page.
  `frame_ts` is the wall time of the newest frame the model could have seen when it decided.
  The client refuses (nack) a command decided before the user's last input. For "model" and
  "fast" commands it also refuses (needs_ok) a click or Enter that would submit a form or press
  a send/submit/buy/pay/order/delete/confirm control, unless "confirmed" says the user said yes.

Agent -> computer RPC `computer.stop`: drop queued commands, release held input.
Agent -> computer RPC `computer.state`: {"url", "title", "scroll_y", ...} for tests.

Computer -> everyone, data topic `computer.events`: {"type": "user_input"|"stop"|"speech_end", "ts": float, ...}
  and after each command that ran: {"type": "timing", "cmd_id", "source", "lines", "capture_to_ready_ms",
  "ready_to_start_ms", "execution_ms", "screen_to_action_ms"} (the voice page's latency panel).

Command lines (one action each):
    click "label" | click X Y          type "text"          press KEY[+KEY]
    scroll up|down [N]                 open URL              back | forward
    wait MS
X Y are 0-1000 across and down the frame the model sees; the client maps them to frame
pixels before a backend sees them.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

RPC_ACT = "computer.act"
RPC_STOP = "computer.stop"
RPC_STATE = "computer.state"
TOPIC_EVENTS = "computer.events"

VERBS = {"click", "double", "type", "press", "scroll", "open", "back", "forward", "wait"}


@dataclass
class Command:
    verb: str
    target: str | None = None
    x: float | None = None
    y: float | None = None
    text: str | None = None
    amount: float | None = None

    def __str__(self) -> str:
        if self.x is not None:
            return f"{self.verb} {self.x:.0f} {self.y:.0f}"
        arg = self.target or self.text or (self.amount if self.amount is not None else "")
        return f"{self.verb} {arg}".strip()


def parse_line(line: str) -> Command:
    try:
        parts = shlex.split(line.strip())
    except ValueError as e:
        raise ValueError(f"cannot parse {line!r}: {e}") from None
    if not parts:
        raise ValueError("empty line")
    verb, args = parts[0].lower(), parts[1:]
    if verb not in VERBS:
        raise ValueError(f"unknown verb {verb!r}, use one of {sorted(VERBS)}")
    if verb in ("click", "double"):
        if len(args) == 2 and all(re.fullmatch(r"-?\d+(\.\d+)?", a) for a in args):
            return Command(verb, x=float(args[0]), y=float(args[1]))
        if not args:
            raise ValueError(f"{verb} needs a label or X Y")
        return Command(verb, target=" ".join(args))
    if verb == "type":
        return Command(verb, text=" ".join(args))
    if verb == "press":
        if not args:
            raise ValueError("press needs a key")
        return Command(verb, text=args[0])
    if verb == "scroll":
        direction = (args[0].lower() if args else "down")
        if direction not in ("up", "down"):
            raise ValueError("scroll up|down [N]")
        n = float(args[1]) if len(args) > 1 else 1.0
        return Command(verb, text=direction, amount=n)
    if verb == "open":
        if not args:
            raise ValueError("open needs a URL")
        url = args[0]
        if not re.match(r"^[a-z]+://", url):
            url = "https://" + url
        return Command(verb, target=url)
    if verb == "wait":
        return Command(verb, amount=float(args[0]) if args else 300.0)
    return Command(verb)
