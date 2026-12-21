"""Wire protocol between the agent and the computer client.

Agent -> computer RPC `computer.act`, payload:
    {"cmd_id": str, "lines": [str], "frame_ts": float, "ready_ts": float, "source": "model"|"fast"|"instant",
     "ok_id": str (optional)}
  reply: {"cmd_id", "status": "ok"|"nack"|"needs_ok"|"error", "results": [str], "timing": {...}, "shown_ts"}
  `shown_ts`, when a command loaded a page: frames captured after it show the new page.
  `frame_ts` is the wall time of the newest frame the model could have seen when it decided.
  The client refuses (nack) a command decided before the user's last input. It refuses
  (needs_ok) any click or key that would submit, send, buy, pay or delete, judged by the element
  it would actually hit: the reply then also carries "ok_id" and "ask", what exactly would happen,
  and results ends with "needs the user's OK: <ask>". The same lines sent again with that ok_id
  within 60 s (the user's yes) run from the held line on (the lines before it ran already) and may do
  exactly that, once. Anything else runs as a new command, except that until then a click that lands on
  the held click's element (by id, point or label, from either model) is held as the same step: needs_ok,
  with the same ask and a new ok_id for its own lines.
  On a yes the held line is judged by what the user did after they were asked, not by frame_ts. When
  it may not run, status is "needs_ok" and nothing ran: results are "nothing ran: <why>" and
  "needs the user's OK: <ask>", and the reply's ok_id and ask are what to ask now. The same ok_id
  (unspent: the user's next yes counts) when they used the mouse or keyboard after being asked, are
  still speaking, or the screen at the click's point changed since; a new one with a new ask when what
  is there changed (another row or button: the ask names the row of anything in a list, table or
  row), or when the ok_id was spent or late. A stop after they were asked is a plain "nack".
  A click by coordinates is not run (status "error") when the screen around the point changed after
  frame_ts or frame_ts is too old to tell, when what is under the point moved on the page since, or,
  from the fast executor, when it would land on the page's background: look again.
  "instant" commands may only be INSTANT_LINES.
  Only participants whose identity starts with "agent-" may call computer.act, .hold or .state.

Agent -> computer RPC `computer.stop`: drop queued commands, release held input.
Agent -> computer RPC `computer.hold`, payload "on" or "off": while the user talks over work in
  progress, until their words are in. "on" cuts off the line running now and refuses every new line
  but instant ones until "off", a stop, or HOLD_S; it is logged as stop_rpc (reason "hold") because
  from then on the computer is as stopped as after a stop. Unlike a stop it refuses nothing after "off".
Agent -> computer RPC `computer.state`: {"url", "title", "scroll_y", ...} for tests.
Agent -> computer RPC `computer.elements`: the clickable elements on the screen now, one per line:
  `#12 button "Next week" 612,88` (an id, a role, a name, empty for an icon with none, and its middle in
  0-1000). An id names that very element, with its role, name and place, for as long as it stays there, in
  every list; another element in its place is not it. Nothing a person cannot see is listed.
Agent -> computer RPC `computer.show`, payload {"items": [...], "clear": [...]}: draws over any app (sky/marks.py):
  text, check, circle, rect, arrow, line and path items at 0-1000 points of the frame, each with an optional id
  (drawn again with an id, an item replaces the one drawn with it). "clear" removes ids, "caption" (Sky's line)
  or "all", before the items are drawn. reply: {"shown": [each item drawn, with its id], "cleared": [ids],
  "errors": [one for each item not drawn]}, or an error with nowhere to draw. Only for "agent-" identities.

Computer -> everyone, data topic `computer.events`: {"type": "user_input"|"stop"|"speech_end", "ts": float, ...}
  and after each command that ran: {"type": "timing", "cmd_id", "source", "lines", "capture_to_ready_ms",
  "ready_to_start_ms", "execution_ms", "screen_to_action_ms"} (the voice page's latency panel).

Command lines (one action each):
    click #ID | click "label" | click X Y          type "text"          press KEY[+KEY]
    scroll up|down [N] [#ID]           open URL              back | forward
    wait MS               drag X1 Y1 X2 Y2 | drag #ID X Y                     launch "App Name"
X Y are 0-1000 across and down the frame the model sees; the client maps them to frame
pixels before a backend sees them. A click by #ID clicks the middle of that listed element, as a
click by point, and only while what is there is that element. A click by point or id may say what it
is after it (click X Y "the trash icon"): on something with no name of its own, a risky word there asks
the user first, as a risky name does.
`type "text" into #ID` (or into "label") is a click on the field, then the typing.
A drag presses the mouse at the first point (or the listed element's middle), moves it to the second and lets go:
where it starts is judged as a click there is, and a drop onto the Trash or anything with a risky name asks first.
`launch "App Name"` starts that app or brings it to the front (desktop only).
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

RPC_ACT = "computer.act"
RPC_STOP = "computer.stop"
RPC_HOLD = "computer.hold"
RPC_STATE = "computer.state"
RPC_ELEMENTS = "computer.elements"
RPC_SHOW = "computer.show"
TOPIC_EVENTS = "computer.events"

# The only lines a spoken instant command maps to (sky/grammar.py); nothing else runs as "instant".
INSTANT_LINES = {"scroll down 1", "scroll up 1", "back", "forward", "press pagedown", "press pageup", "press cmd+z"}

_MODS = {"cmd", "command", "meta", "ctrl", "control", "alt", "option", "opt", "shift"}
VERBS = {"click", "double", "type", "press", "scroll", "open", "back", "forward", "wait", "drag", "launch"}
_NUM = r"-?\d+(\.\d+)?"


@dataclass
class Command:
    verb: str
    target: str | None = None
    x: float | None = None
    y: float | None = None
    text: str | None = None
    amount: float | None = None
    source: str | None = None  # who decided it: "model", "fast" or "instant"
    frame_ts: float | None = None  # the frame it was decided on (set by the client)
    ref: int | None = None  # an element id from a list: click #12
    desc: str | None = None  # what the model says a click by point or id hits
    expect: dict | None = None  # the listed element (role, name, node), which must be what the point hits (set by the client)
    quoted: str | None = None  # a point written in quotes: click "12 30"
    x2: float | None = None  # where a drag lets go
    y2: float | None = None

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
        desc = args[2] if len(args) == 3 else None
        if len(args) in (2, 3) and all(re.fullmatch(_NUM, a) for a in args[:2]):
            return Command(verb, x=float(args[0]), y=float(args[1]), desc=desc)
        if len(args) in (1, 2) and re.fullmatch(r"#\d+", args[0]):
            return Command(verb, ref=int(args[0][1:]), desc=args[1] if len(args) == 2 else None)
        # A point in quotes ("253 142", "(704, 116)") is no label (12-20 baseline: both models wrote them), unless
        # something on the screen bears exactly that text (sky/client.py).
        if len(args) == 1 and (m := re.fullmatch(r"\(?\s*(\d+(?:\.\d+)?)\s*[,\s]\s*(\d+(?:\.\d+)?)\s*\)?", args[0])):
            return Command(verb, x=float(m[1]), y=float(m[2]), quoted=args[0])
        if not args:
            raise ValueError(f"{verb} needs a label or X Y")
        return Command(verb, target=" ".join(args))
    if verb == "type":  # a written \n means a line break, which presses Enter
        return Command(verb, text=" ".join(args).replace("\\n", "\n"))
    if verb == "press":
        if not args:
            raise ValueError("press needs a key")
        args = [a for a in args if a != "+"]  # "press command + z": 5 undos failed on the lone "+" (Roy, 12-21)
        # Both models also write a key as words ("arrow left", "left arrow", "page down"): one key, not "arrow"
        # with a stray word, which the gate took for an unknown shortcut (S1, 12-20).
        words = " ".join(args).lower()
        if m := re.fullmatch(r"(?:arrow\s*)?(left|right|up|down)(?:\s*arrow)?(?:\s+key)?", words):
            return Command(verb, text="Arrow" + m[1].capitalize())
        if m := re.fullmatch(r"page\s*(up|down)(?:\s+key)?", words):
            return Command(verb, text="Page" + m[1].capitalize())
        # "press command w" (S1 desktop, 12-21): modifiers written with spaces are one chord.
        if len(args) > 1 and all(a.lower().strip("+") in _MODS for a in args[:-1]):
            return Command(verb, text="+".join(a.strip("+") for a in args))
        return Command(verb, text=args[0])
    if verb == "scroll":
        ref = int(args.pop()[1:]) if args and re.fullmatch(r"#\d+", args[-1]) else None
        direction = (args[0].lower() if args else "down")
        if direction not in ("up", "down") or len(args) > 2:
            raise ValueError("scroll up|down [N] [#ID]")
        n = float(args[1]) if len(args) > 1 else 1.0
        return Command(verb, text=direction, amount=n, ref=ref)
    if verb == "open":
        if not args:
            raise ValueError("open needs a URL")
        url = args[0]
        if not re.match(r"^[a-z]+://", url, re.I):
            url = "https://" + url
        if not re.match(r"^https?://", url, re.I):
            raise ValueError("open takes http or https URLs only")
        return Command(verb, target=url)
    if verb == "wait":
        return Command(verb, amount=float(args[0]) if args else 300.0)
    if verb == "drag":
        if len(args) == 4 and all(re.fullmatch(_NUM, a) for a in args):
            return Command(verb, x=float(args[0]), y=float(args[1]), x2=float(args[2]), y2=float(args[3]))
        if len(args) == 3 and re.fullmatch(r"#\d+", args[0]) and all(re.fullmatch(_NUM, a) for a in args[1:]):
            return Command(verb, ref=int(args[0][1:]), x2=float(args[1]), y2=float(args[2]))
        raise ValueError("drag X1 Y1 X2 Y2 | drag #ID X Y")
    if verb == "launch":
        if not args:
            raise ValueError('launch needs an app name: launch "Finder"')
        return Command(verb, target=" ".join(args))
    return Command(verb)


def expand(lines: list[str]) -> list[str]:
    """`type "x" into #12` (or into "Name") as the two lines it is: a click on the field, then the typing."""
    out = []
    for line in lines:
        try:
            parts = shlex.split(line)
        except ValueError:
            parts = []
        # The text brain also writes `type "x" into "Search" and press enter` (S6, 12-20): it was typed word for word.
        enter = len(parts) == 7 and [p.lower() for p in parts[4:]] == ["and", "press", "enter"]
        if (len(parts) == 4 or enter) and parts[0].lower() == "type" and parts[2].lower() == "into":
            target = parts[3] if re.fullmatch(r"#\d+", parts[3]) else shlex.quote(parts[3])
            out += [f"click {target}", f"type {shlex.quote(parts[1])}"] + (["press enter"] if enter else [])
        else:
            out.append(line)
    return out
