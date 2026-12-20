"""What Sky draws on the screen over any app: text, check marks, circles, boxes, arrows, lines and freehand paths
at points 0-1000 across and down the frame Sky sees (as its clicks are), and its own line in a color and size.

The computer (sky/client.py) keeps the Board. Over the desktop sky/overlay.py draws it in a window the frames show,
so Sky sees what it drew; in browser mode PAGE_JS draws it in a layer over the page. Both draw the strokes made here.
Sky's line comes as the text brain's transcript, its style in the attribute "sky.style" (JSON).
"""

from __future__ import annotations

import math
import re

DRAWING_TITLE = "Sky drawing"  # the overlay's drawing window: the frames leave out only its caption (sky/desktop.py)
COLORS = {"red": "#ff3b30", "orange": "#ff9500", "yellow": "#ffcc00", "green": "#34c759", "teal": "#30b0c7",
          "blue": "#0a84ff", "purple": "#af52de", "pink": "#ff2d55", "brown": "#a2845e", "gray": "#8e8e93",
          "grey": "#8e8e93", "white": "#ffffff", "black": "#000000"}
SHAPES = ("text", "check", "circle", "rect", "arrow", "line", "path")
INK = {"text": "black", "check": "green"}  # the rest red, a reviewer's pen; each stroke gets a halo that reads on anything
SIZE = {"text": 24, "check": 32}  # points
WIDTH = 4
CAPTION_SIZE = 15  # Sky's line unstyled (sky/overlay.py)


def color(value) -> str:
    """#rrggbb for a name ("red", "bright red") or a hex color."""
    c = str(value).strip().lower()
    c = next((COLORS[w] for w in reversed(c.split()) if w in COLORS), c)
    if re.fullmatch(r"#[0-9a-f]{3}", c):
        c = "#" + "".join(ch * 2 for ch in c[1:])
    if not re.fullmatch(r"#[0-9a-f]{6}", c):
        raise ValueError(f"unknown color {value!r}: use a name ({', '.join(COLORS)}) or #rrggbb")
    return c


def halo(hex_color: str) -> str:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return "#000000" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.6 else "#ffffff"


def _num(v, what: str) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number, not {v!r}") from None


def _xy(v, what: str) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise ValueError(f"{what} must be [x, y]")
    return [_num(v[0], what), _num(v[1], what)]


def style(s: dict) -> dict:
    """A line's style as given ({"color": "red", "size": 40}), checked: a hex color, a size in points."""
    out = {}
    if s.get("color"):
        out["color"] = color(s["color"])
    if s.get("size"):
        out["size"] = _num(s["size"], "size")
    return out


def item(d, auto_id: str) -> dict:
    """One item as the decision gives it, checked and in one shape per type; ValueError says what is wrong."""
    if not isinstance(d, dict) or d.get("type") not in SHAPES:
        raise ValueError(f"each item needs a type: {', '.join(SHAPES)}")
    kind = d["type"]
    out = {"id": str(d.get("id") or auto_id), "type": kind, "color": color(d.get("color") or INK.get(kind, "red"))}
    if kind in ("text", "check"):
        out["at"] = _xy([d.get("x"), d.get("y")], f"{kind}'s x and y")
        out["size"] = _num(d.get("size") or SIZE[kind], "size")
    if kind == "text":
        if not str(d.get("text") or "").strip():
            raise ValueError("text needs its text")
        out["text"] = str(d["text"]).strip()
    elif kind in ("circle", "rect"):
        box = d.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            raise ValueError(f"{kind} needs a box [x0, y0, x1, y1]")
        (x0, y0), (x1, y1) = _xy(box[:2], "box"), _xy(box[2:], "box")
        out["box"] = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
    elif kind in ("arrow", "line"):
        out["from"], out["to"] = _xy(d.get("from"), f"{kind}'s from"), _xy(d.get("to"), f"{kind}'s to")
    elif kind == "path":
        points = d.get("points")
        if not isinstance(points, (list, tuple)) or len(points) < 2:
            raise ValueError("path needs two or more points [[x, y], ...]")
        out["points"] = [_xy(p, "each point") for p in points]
    if kind not in ("text", "check"):
        out["width"] = _num(d.get("width") or WIDTH, "width")
    return out


def describe(m: dict) -> str:
    """An item in a few words, for the model to name it again: m3 text "Ryan 0" at 300,120."""
    if "at" in m:
        words = ' "{}"'.format(m["text"]) if m["type"] == "text" else ""
        return f"{m['id']} {m['type']}{words} at {m['at'][0]:.0f},{m['at'][1]:.0f}"
    if "box" in m:
        a, b = m["box"][:2], m["box"][2:]
    elif "from" in m:
        a, b = m["from"], m["to"]
    else:
        a, b = m["points"][0], m["points"][-1]
    return f"{m['id']} {m['type']} from {a[0]:.0f},{a[1]:.0f} to {b[0]:.0f},{b[1]:.0f}"


class Board:
    """What is drawn now, by id in drawing order, and Sky's line with its style."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.line: dict | None = None  # {"text", "style"}
        self.count = 0

    def show(self, items: list, clear) -> tuple[list[dict], list[str], list[str]]:
        """Clears first (ids, "caption" for Sky's line, or "all"), then draws; an item with the id of one drawn
        replaces it. Returns the items drawn, the ids cleared, and why each item that was not drawn was not."""
        clear = [clear] if isinstance(clear, str) else list(clear)
        gone = [i for i in self.items if "all" in clear or i in clear]
        for i in gone:
            del self.items[i]
        if self.line and ("all" in clear or "caption" in clear):
            self.line = None
            gone.append("caption")
        drawn, errors = [], []
        for n, d in enumerate(items, 1):
            self.count += 1
            try:
                m = item(d, f"m{self.count}")
            except ValueError as e:
                errors.append(f"item {n} not drawn: {e}")
                continue
            self.items.pop(m["id"], None)
            self.items[m["id"]] = m
            drawn.append(m)
        return drawn, gone, errors

    def say(self, text: str, given: dict | None) -> dict:
        """Sky's new line. Its style goes over the style the line shown had when the words are the same ("in red",
        then "bigger"); a line with no style is plain."""
        kept = self.line["style"] if given and self.line and self.line["text"] == text else {}
        self.line = {"text": text, "style": {**kept, **style(given or {})}}
        return self.line


def strokes(items, size: tuple[float, float], top: float = 0.0) -> list[dict]:
    """The items as what a renderer draws, in its own units: size is the frame's (points over the desktop, CSS
    pixels in a page), top what the frame shows above the drawing area (the browser's address bar). Each is a
    "text" (left end and middle of its first line at "at"), a polyline "line" or an "ellipse" [cx, cy, rx, ry]."""
    w, h = size

    def p(xy):
        return [xy[0] / 1000 * w, xy[1] / 1000 * h - top]

    out = []
    for m in items:
        ink = {"color": m["color"], "halo": halo(m["color"])}
        kind = m["type"]
        if kind == "text":
            out.append({"text": m["text"], "at": p(m["at"]), "size": m["size"], **ink})
        elif kind == "check":
            (x, y), s = p(m["at"]), m["size"]
            out.append({"line": [[x - .4 * s, y], [x - .1 * s, y + .3 * s], [x + .45 * s, y - .35 * s]], "width": s / 7, **ink})
        elif kind in ("circle", "rect"):
            (x0, y0), (x1, y1) = p(m["box"][:2]), p(m["box"][2:])
            out.append({"ellipse": [(x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2]} if kind == "circle"
                       else {"line": [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]})
            out[-1].update(width=m["width"], **ink)
        elif kind in ("arrow", "line"):
            a, b = p(m["from"]), p(m["to"])
            out.append({"line": [a, b], "width": m["width"], **ink})
            if kind == "arrow":
                head, angle = max(14.0, 4 * m["width"]), math.atan2(b[1] - a[1], b[0] - a[0])
                wing = [[b[0] - head * math.cos(angle + s), b[1] - head * math.sin(angle + s)] for s in (0.45, -0.45)]
                out.append({"line": [wing[0], b, wing[1]], "width": m["width"], **ink})
        else:
            out.append({"line": [p(q) for q in m["points"]], "width": m["width"], **ink})
    return out


# Draws {"strokes", "caption"} in a layer over the page: in the top layer where the browser has one (over dialogs and
# full screen video), clicks and hit tests going through it. Built element by element with no style markup, so a page's
# CSP and Trusted Types (Google's sites) let it be; its shadow root keeps the page's styles off it.
PAGE_JS = r"""
(v) => {
  let host = document.getElementById('__skyMarks');
  if (!host) {
    host = document.createElement('div'); host.id = '__skyMarks';
    host.style.cssText = 'position:fixed;inset:0;width:100vw;height:100vh;margin:0;padding:0;border:0;background:transparent;'
      + 'overflow:visible;pointer-events:none;z-index:2147483647;';
    host.__sky = host.attachShadow({mode: 'closed'});
    document.documentElement.appendChild(host);
  }
  if (host.showPopover) {  // again each time: above dialogs opened since
    host.popover = 'manual';
    try { host.hidePopover(); } catch (e) {}
    try { host.showPopover(); } catch (e) {}
  }
  const add = (parent, tag, attrs) => {
    const e = parent.appendChild(document.createElementNS('http://www.w3.org/2000/svg', tag));
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  };
  const svg = add(document.createDocumentFragment(), 'svg', {width: '100%', height: '100%', overflow: 'visible'});
  for (const s of v.strokes) {
    if (s.text !== undefined) {
      const t = add(svg, 'text', {x: s.at[0], y: s.at[1], 'font-size': s.size, 'font-weight': 600, fill: s.color,
        'font-family': "-apple-system, system-ui, 'Helvetica Neue', sans-serif", 'dominant-baseline': 'central',
        stroke: s.halo, 'stroke-width': Math.max(2, s.size / 8), 'stroke-linejoin': 'round', 'paint-order': 'stroke'});
      s.text.split('\n').forEach((words, i) => { add(t, 'tspan', {x: s.at[0], dy: i ? '1.2em' : 0}).textContent = words; });
      continue;
    }
    for (const [color, width] of [[s.halo, s.width + 3], [s.color, s.width]]) {
      add(svg, s.ellipse ? 'ellipse' : 'polyline', {fill: 'none', stroke: color, 'stroke-width': width, 'stroke-linecap': 'round',
        'stroke-linejoin': 'round', ...(s.ellipse ? {cx: s.ellipse[0], cy: s.ellipse[1], rx: s.ellipse[2], ry: s.ellipse[3]}
                                                  : {points: s.line.map(p => p.join(',')).join(' ')})});
    }
  }
  const parts = [svg];
  if (v.caption) {
    const line = document.createElement('div');
    line.textContent = v.caption.text;
    line.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);max-width:90vw;width:max-content;'
      + 'padding:.35em .9em;border-radius:1.3em;background:rgba(18,18,20,.82);text-align:center;box-shadow:0 4px 18px rgba(0,0,0,.3);'
      + "font:500 15px/1.25 -apple-system,system-ui,'Helvetica Neue',sans-serif;color:#fff;";
    if (v.caption.color) line.style.color = v.caption.color;
    if (v.caption.size) line.style.fontSize = v.caption.size + 'px';
    parts.push(line);
  }
  host.__sky.replaceChildren(...parts);
}
"""

# Each new page in the agent's browser gets what is drawn now (the backend's binding __skyMarks).
PAGE_INIT_JS = f"""
if (window.top === window) addEventListener('DOMContentLoaded', () => window.__skyMarks().then(v =>
  v && (v.strokes.length || v.caption) && ({PAGE_JS})(v)));
"""
