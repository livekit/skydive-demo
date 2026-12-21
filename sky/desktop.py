"""macOS desktop backend: ScreenCaptureKit frames, CGEvent input, accessibility label clicks, takeover tap.

Needs Screen Recording and Accessibility for the app that launched this process.
`python -m sky.desktop --check` says which are missing and how to grant them; run by Skydive.app, it also asks macOS to prompt.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import difflib
import glob
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque

import ApplicationServices as AS
import objc
import Quartz as Q
import ScreenCaptureKit as SCK
from AppKit import NSFileManager, NSRunningApplication, NSWorkspace, NSWorkspaceOpenConfiguration
from CoreMedia import CMSampleBufferGetImageBuffer, CMSampleBufferGetSampleAttachmentsArray, CMTimeMake
from Foundation import NSURL, NSArray, NSBundle, NSObject
from PIL import Image, ImageChops

from .backend import (DRAG_HOLD_S, DRAG_STEP_S, DRAG_STEPS, RISKY_WORDS, DoublePress, Frame, NeedsOK, OnFrame, OnUserInput,
                      described_risk, drag_risk, fold, icon_risk, named, nothing_there, unhint)
from .marks import DRAWING_TITLE
from .protocol import Command

log = logging.getLogger(__name__)

AX_TIMEOUT_S = 1.5
MAGIC = 0x5C7D  # kCGEventSourceUserData on every event we post, so the takeover tap skips them
LONG_EDGE = 1280
# The display refreshes at 60 Hz: at 4 fps a new button waited up to 250 ms just to be captured.
CAPTURE_FPS = 60
# A changed screen is sent again this much later, as sky/browser.py does. The executor skips frames from
# before its command settled (sky/fast.py), and a click changes the screen once: its first frame after a
# click then came only with T7's next button (or the 1 s heartbeat), which it took for the click's own
# doing (a miss, and the 1195 ms click).
REFINE_S = 0.12
# A click's focus reaches accessibility a little after the click (probes: "Full name" clicked, then
# nothing focused): typing looks again for up to FOCUS_TRIES x FOCUS_WAIT_S before it gives up.
FOCUS_TRIES = 6
FOCUS_WAIT_S = 0.05
# A popup that took the focus (Chrome's "Show notifications" bubble, Roy 12-21) is no reason to give up typing: the
# field typed in or clicked this recently is clicked again, once, when it is still there.
FIELD_BACK_S = 30.0
APP_DIRS = ("/Applications", "/System/Applications", "~/Applications")
FINDER = "/System/Library/CoreServices/Finder.app"
LAUNCH_WAIT_S = 3.0

# ---- pure logic (no permissions needed, unit tested) ----

# Index is the kVK_ANSI_* virtual keycode; \0 marks codes that are not plain characters.
_ANSI = "asdfhgzxcv\0bqweryt123465=97-80]ou[ip\0lj'k;\\,/nm.\0\0`"
KEYCODES = {c: i for i, c in enumerate(_ANSI) if c != "\0"} | {
    "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 117,
    "esc": 53, "escape": 53, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
# A US keyboard's shifted symbols: "#" is shift+3.
SHIFTED = dict(zip('!@#$%^&*()_+{}|:"<>?~', "1234567890-=[]\\;',./`"))
_CMD, _CTRL, _ALT, _SHIFT = (55, Q.kCGEventFlagMaskCommand), (59, Q.kCGEventFlagMaskControl), (58, Q.kCGEventFlagMaskAlternate), (56, Q.kCGEventFlagMaskShift)
MODIFIERS = {
    "cmd": _CMD, "command": _CMD, "meta": _CMD,
    "ctrl": _CTRL, "control": _CTRL,
    "alt": _ALT, "option": _ALT, "opt": _ALT,
    "shift": _SHIFT,
}


def parse_chord(chord: str) -> tuple[list[int], int, int]:
    """'cmd+shift+t' -> (modifier keycodes, keycode, event flags). Accepts Playwright names like ArrowDown."""
    *mods, key = (p.strip().lower().replace("_", "") for p in chord.split("+"))
    codes, flags = [], 0
    for m in mods:
        if m not in MODIFIERS:
            raise ValueError(f"unknown modifier {m!r} in {chord!r}, use cmd, ctrl, alt or shift")
        codes.append(MODIFIERS[m][0])
        flags |= MODIFIERS[m][1]
    key = key.removeprefix("arrow")
    if key in SHIFTED:
        key = SHIFTED[key]
        if not flags & _SHIFT[1]:
            codes.append(_SHIFT[0])
            flags |= _SHIFT[1]
    if key not in KEYCODES:
        raise ValueError(f"unknown key {key!r} in {chord!r}")
    return codes, KEYCODES[key], flags


def type_segments(text: str, max_units: int = 20) -> list[str | int]:
    """Unicode-string chunks of at most max_units UTF-16 units (the CGEvent limit); newline and tab become keycodes."""
    out: list[str | int] = []
    chunk, units = "", 0
    for ch in text:
        if ch in "\n\t":
            if chunk:
                out.append(chunk)
                chunk, units = "", 0
            out.append(KEYCODES["enter" if ch == "\n" else "tab"])
            continue
        n = 2 if ord(ch) > 0xFFFF else 1
        if units + n > max_units:
            out.append(chunk)
            chunk, units = "", 0
        chunk += ch
        units += n
    if chunk:
        out.append(chunk)
    return out


def capture_size(width_pt: float, height_pt: float, scale: float, long_edge: int = LONG_EDGE) -> tuple[int, int]:
    """Frame size for a display: its native pixels, downscaled (never up) so the long edge fits long_edge."""
    w, h = width_pt * scale, height_pt * scale
    k = min(1.0, long_edge / max(w, h))
    return round(w * k), round(h * k)


def frame_to_screen(x: float, y: float, display: tuple, frame: tuple) -> tuple[float, float]:
    """Frame pixel -> global screen point. display is (x, y, w, h) in points, frame is (w, h) in pixels."""
    dx, dy, dw, dh = display
    return dx + x * dw / frame[0], dy + y * dh / frame[1]


def screen_to_frame(x: float, y: float, display: tuple, frame: tuple) -> tuple[float, float]:
    dx, dy, dw, dh = display
    return (x - dx) * frame[0] / dw, (y - dy) * frame[1] / dh


def luma_thumb(img: Image.Image) -> Image.Image:
    return img.reduce(8).convert("L")


def frame_changed(prev: Image.Image | None, cur: Image.Image, threshold: int = 8) -> bool:
    """True when any 8x8 cell's mean brightness moved more than threshold (0-255): a typed letter does, noise does not."""
    return prev is None or ImageChops.difference(prev, cur).getextrema()[1] > threshold


INTERACTIVE = {
    "AXButton", "AXLink", "AXTextField", "AXSearchField", "AXTextArea", "AXComboBox", "AXMenuItem",
    "AXMenuBarItem", "AXCheckBox", "AXPopUpButton", "AXRadioButton", "AXTab",
}
# An editable field's value is what the user typed, not its label.
EDITABLE = {"AXTextField", "AXSearchField", "AXTextArea", "AXComboBox"}


# Slack writes "I’m", the models "I'm": the label was not found, and the fallback by sight landed on Send (Roy, 12-21).
_QUOTES = str.maketrans("‘’‛“”„", "'''\"\"\"")


def _norm(s: str) -> str:
    return " ".join(s.translate(_QUOTES).split()).casefold()


def node_labels(node: dict) -> list[str]:
    keys = ("title", "description", "placeholder", "value", "help")
    if node.get("role") in EDITABLE:
        keys = ("title", "description", "placeholder", "help")
    return [node[k] for k in keys if node.get(k)]


# The desktop adds what quits apps, overwrites files or throws away unsaved work.
RISKY_DESKTOP = RISKY_WORDS + r"|\b(quit|replace|don['’]t save)\b|終了|置き換え|保存しない|退出|替换|不保存"
CLICKABLE = {"AXButton", "AXLink", "AXMenuItem", "AXMenuBarItem", "AXPopUpButton", "AXMenuButton", "AXCheckBox",
             "AXRadioButton", "AXDisclosureTriangle"}
BUTTONS = {"AXButton", "AXLink", "AXPopUpButton", "AXMenuButton"}
# A chain walks up from an element only this far, and stops below these.
CHAIN_DEPTH = 8
CHAIN_TOP = {"AXWindow", "AXApplication", "AXWebArea"}


def clickable(node: dict) -> bool:
    return node.get("role") in CLICKABLE or "AXPress" in node.get("actions", ())


def click_risk(chain: list[dict]) -> str | None:
    """What a click would set off, judged on chain: the element under the point, then its ancestors.
    Accessibility has no notion of a form, so names decide: the element's own (static text inside
    a button counts), then those of every clickable ancestor. A text field's labels never do:
    clicking "Delete reason" only focuses it."""
    for i, node in enumerate(chain):
        if (i and not clickable(node)) or node.get("role") in EDITABLE:
            continue
        for text in node_labels(node):
            if re.search(RISKY_DESKTOP, fold(text), re.IGNORECASE):
                return f'click "{" ".join(text.split())[:80]}"'
    return None


def drop_risk(chain: list[dict]) -> str | None:
    """What letting go of a drag on chain would set off, in a click's words: the Dock's Trash (whatever its name in
    the user's language), or what a click there would."""
    if any(node.get("subrole") == "AXTrashDockItem" for node in chain):
        return "click the Trash"
    return click_risk(chain)


def is_search_field(chain: list[dict]) -> bool:
    """Where Enter searches or opens a page: a search field, or a browser's address bar (a field in a toolbar named for
    an address or a search: Chrome's "Address and search bar", which held every search for a yes, Roy 12-21)."""
    f = chain[0]
    return (f.get("role") == "AXSearchField" or f.get("subrole") == "AXSearchField"
            or (f.get("role") in EDITABLE and any(n.get("subrole") == "AXLandmarkSearch" for n in chain[1:]))
            or (f.get("role") in EDITABLE and any(n.get("role") == "AXToolbar" for n in chain[1:])
                and any(re.search(r"\b(address|search)\b", t, re.I) for t in node_labels(f))))


LISTS = {"AXList", "AXMenu", "AXOutline", "AXTable", "AXComboBox"}


def on_choice(chain: list[dict]) -> bool:
    """Where Enter picks what has focus: a suggestion in an autocomplete list (Gmail's To field: "Neil Dwyer
    neil.dwyer@livekit.io", held as a submit, Roy 12-21; Chrome gives a list's option as text in it), a menu item, a
    list's row, or a combobox with its list open."""
    f = chain[0]
    if f.get("role") == "AXComboBox":
        return bool(f.get("expanded"))
    return f.get("role") in ("AXMenuItem", "AXRow") or (
        f.get("role") in ("AXStaticText", "AXGroup") and any(n.get("role") in LISTS for n in chain[1:3]))


def _focus_label(chain: list[dict]) -> str:
    return " ".join(next(iter(node_labels(chain[0])), chain[0].get("role") or "").split())[:80]


def _shortcut(chord: str) -> bool:
    """A character key without cmd or ctrl: typed into a text field, elsewhere often a shortcut (Gmail: # deletes)."""
    mods, key, _ = parse_chord(chord)
    return _ANSI[key:key + 1] not in ("", "\0") and not {_CMD[0], _CTRL[0]} & set(mods)


def key_needs_focus(chord: str) -> bool:
    return parse_chord(chord)[1] in (KEYCODES["enter"], KEYCODES["space"], KEYCODES["backspace"], KEYCODES["delete"]) \
        or _shortcut(chord)


def pressed(chord: str, focus: list[dict] | None) -> dict | None:
    """The focused button or link that chord presses as a click on it would: Space alone. Not Enter, which a Mac
    window gives to its default button, whatever has focus."""
    mods, key, _ = parse_chord(chord)
    return focus[0] if focus and not mods and key == KEYCODES["space"] and focus[0].get("role") in BUTTONS else None


def key_risk(chord: str, focus: list[dict] | None, reading: str | None = None) -> str | None:
    """What pressing chord would set off. focus is the focused element and its ancestors, [] when
    nothing has focus, None when accessibility could not tell. reading: what the executor's model reads the
    focused button as, where it has no name."""
    mods, key, _ = parse_chord(chord)
    what, cmd = f"press {chord}", _CMD[0] in mods
    if cmd and key == KEYCODES["q"]:
        return f"{what}, which quits the app"
    if cmd and key == KEYCODES["w"]:
        return f"{what}, which closes the window or tab"
    if cmd and key == KEYCODES["z"] and mods == [_CMD[0]]:
        return None  # undo: the user's way back, which redo takes back in turn
    if not key_needs_focus(chord):
        return None
    if focus is None:
        return f"{what}, where accessibility cannot tell what has focus"
    text = bool(focus) and focus[0].get("role") in EDITABLE
    if key == KEYCODES["enter"]:
        if text and is_search_field(focus):
            return None
        if focus and not mods and on_choice(focus):
            return (risk := click_risk(focus)) and f"{what} to {risk}"
        if text and not cmd and not message_box(focus):  # picks a suggestion, searches, moves on (Roy, 12-21)
            return None
        return f'{what} in "{_focus_label(focus)}", which may submit, send or confirm it' if focus \
            else f"{what}, which may confirm whatever dialog is open"
    if key == KEYCODES["space"]:
        if button := pressed(chord, focus):  # asks when a click on it would
            if risk := click_risk(focus):
                return f"{what} to {risk}"
            if not named(describe(button)["name"]) and (why := icon_risk(reading)):
                return f"{what} to click the icon with no name, {why}"
            return None
        return f'{what} on "{_focus_label(focus)}", which presses it' if focus and not text and clickable(focus[0]) else None
    if _shortcut(chord):
        return None if text else f'{what} {f"on \"{_focus_label(focus)}\"" if focus else "on the screen"}, which may run one of its keyboard shortcuts'
    return None if text else f"{what}, which may delete the selection or move it to the Trash"


def message_box(focus: list[dict]) -> bool:
    """Where Enter sends what was typed to someone: a chat or reply box ("Message to neil", "Reply", "Write a
    comment"). Roy (12-21): every other Enter in a field (a To field's suggestion, a subject, a search, a form's
    next field) runs without a question; the gate's job is what goes out or is gone, not every keystroke."""
    return bool(focus) and any(re.search(r"\b(message to|reply|chat|comment|post|tweet|send a message|write a message)\b",
                                         t, re.I) for n in focus[:3] for t in node_labels(n))


def type_risk(text: str, focus: list[dict] | None) -> str | None:
    """Raises when no text field has focus; else what a line break in text would set off."""
    if focus is None:
        raise ValueError("accessibility cannot tell what has focus; click the field first")
    if not focus or focus[0].get("role") not in EDITABLE:
        raise ValueError("nothing editable has focus; click the field first")
    if (breaks := text.count("\n")) and message_box(focus):
        what = f"type {breaks} line breaks" if breaks > 1 else "type a line break"
        return f'{what} in "{_focus_label(focus)}", which may submit or send it'
    return None


def _contains(rect: tuple, point: tuple) -> bool:
    x, y, w, h = rect
    return x <= point[0] < x + w and y <= point[1] < y + h


def center(rect: tuple) -> tuple[float, float]:
    x, y, w, h = rect
    return x + w / 2, y + h / 2


DIALOGS = {"AXApplicationDialog", "AXApplicationAlertDialog", "AXDialog", "AXSystemDialog"}


def dialog_name(node: dict) -> str | None:
    """The name of a dialog: a web page's new message box is no window of its own, so only this tells the models which
    fields are in it and that two of them are open (Roy's Gmail, 12-21: "Compose: New Message")."""
    if node.get("subrole") in DIALOGS or node.get("role") == "AXSheet":
        return next(iter(node_labels(node)), "") or "dialog"


def bfs(roots, expand, max_nodes: int = 2000, budget_s: float = 0.15):
    """Yield expand(node) breadth-first under each root in turn, within max_nodes and budget_s seconds, each with
    "group": the dialog it is in (dialog_name), or None. What is in a dialog comes first: on Roy's Gmail (12-21) the
    inbox behind the new message spent all 2000 nodes, and its To and body fields were never reached."""
    deadline = time.monotonic() + budget_s
    count = 0
    for root in roots:
        inside, outside = deque(), deque([(root, None)])
        while (inside or outside) and count < max_nodes and time.monotonic() < deadline:
            el, group = (inside or outside).popleft()
            node = expand(el)
            node["group"] = dialog_name(node) or group
            count += 1
            yield node
            (inside if node["group"] else outside).extend((child, node["group"]) for child in node["children"])


def container(node: dict) -> bool:
    """A window, a page or a group around other elements: its middle is whatever happens to be there
    (t1: the window "WebRTC - Wikipedia", and an article's AXGroup "WebRTC" whose middle was a link to Opera).
    Its children carry their own labels."""
    return node.get("role") in CHAIN_TOP or (node.get("role") in ("AXGroup", "AXScrollArea") and bool(node["children"]))


def match_element(nodes, label: str, visible_rects: list[tuple]) -> dict:
    """Best node for label: visible before offscreen, exact before substring, interactive before not,
    first in BFS order on ties; never a container. Raises ValueError with the closest visible labels when
    nothing matches."""
    want = _norm(label)
    best, best_key, seen = None, None, {}
    for node in nodes:
        texts = node_labels(node)
        if not texts or container(node):
            continue
        frame = node.get("frame")
        visible = bool(frame) and frame[2] > 0 and frame[3] > 0 and any(_contains(r, center(frame)) for r in visible_rects)
        if visible:
            seen.setdefault(_norm(texts[0]), texts[0])
        # Each label also less a keyboard shortcut it shows ("N or R New Game"), and less the symbol, emoji, number or
        # count in front of its words: "+Create", "(3) Notifications".
        normed = [u for t in texts for n in (_norm(t), unhint(_norm(t))) for u in (n, re.sub(r"^(?:[\W_]+|\d+[)\s]+)+", "", n))]
        exact = want in normed
        # Short of an exact label, only one that starts with it: "Next" is "Next week", but "Day" was
        # "Today, Sunday" and "Month" was "Previous month" (12-20, Roy's Calendar).
        if not exact and not any(re.match(rf"{re.escape(want)}\b", t) for t in normed):
            continue
        key = (visible, exact, node.get("role") in INTERACTIVE)
        if best_key is None or key > best_key:
            best, best_key = node, key
            if all(key):
                break
    if best is None:
        close = difflib.get_close_matches(want, list(seen), n=10, cutoff=0)
        hint = ", ".join(f'"{seen[c]}"' for c in close) or "none (the app exposes no labels)"
        raise ValueError(f'no element labeled "{label}"; closest visible labels: {hint}')
    if not best_key[0]:
        raise ValueError(f'"{label}" is outside the visible window, scroll to it first')
    return best


# What the element list (sky/client.py) shows, and how it calls each role.
LISTED = {"AXButton": "button", "AXLink": "link", "AXTextField": "field", "AXSearchField": "field", "AXTextArea": "field",
          "AXComboBox": "field", "AXCheckBox": "checkbox", "AXRadioButton": "radio", "AXPopUpButton": "dropdown",
          "AXMenuButton": "button", "AXDisclosureTriangle": "button", "AXTab": "tab", "AXMenuItem": "menuitem",
          "AXSlider": "slider", "AXImage": "icon", "AXRow": "row"}
# The list is read after every act and before each look of a one-off goal: its walk stops here, where a
# big page's tree is only partly read (as a label lookup's, in 0.15 s).
LIST_BUDGET_S = 0.25


def listed(node: dict) -> bool:
    """One the list shows: a control, a picture with a title of its own (Finder's file and folder icons; a page's
    pictures name themselves in their description), or a named row: Slack's sidebar and its search results are rows,
    so Neil could not be clicked or even seen (Roy, 12-21)."""
    role = node.get("role")
    return role in LISTED and (role != "AXImage" or bool(node.get("title"))) and (role != "AXRow" or bool(node_labels(node)))


def describe(node: dict) -> dict:
    """Its role and name as the element list gives them: the name it reads by (a field's never its value), private-use icon glyphs dropped."""
    name = " ".join(re.sub(r"[\ue000-\uf8ff]", "", next(iter(node_labels(node)), "")).split())
    return {"role": LISTED.get(node.get("role")), "name": name if len(name) <= 50 else name[:49] + "…"}


def list_elements(nodes, window: tuple) -> list[dict]:
    """The listed elements among nodes (breadth first) whose middle is in the window, each {"role", "name", "box"}
    in screen points; one inside a listed element that bears its name, or none, is that element."""
    out = []
    for node in nodes:
        frame = node.get("frame")
        if not listed(node) or not frame or frame[2] <= 0 or frame[3] <= 0 or not _contains(window, center(frame)):
            continue
        it = {**describe(node), "box": frame, "node": node.get("el"), **({"group": node["group"]} if node.get("group") else {}),
              **({"multiline": True} if node.get("role") == "AXTextArea" else {}),
              **({"value": node["value"]} if node.get("role") in EDITABLE and node.get("value") else {})}
        if not any(_contains(o["box"], center(frame)) and (not it["name"] or o["name"] == it["name"]) for o in out):
            out.append(it)
    return out


def mark_focused(items: list[dict], focus: dict) -> None:
    """Marks the listed element with the cursor: the smallest one around the focused element's middle, when that is a
    control (a page itself has the focus when no field does, and its middle is on whatever happens to be there)."""
    if listed(focus) and focus.get("frame") and (around := [e for e in items if _contains(e["box"], center(focus["frame"]))]):
        min(around, key=lambda e: e["box"][2] * e["box"][3])["focused"] = True


# ---- macOS glue ----


def permissions() -> dict[str, bool]:
    """Whether this process has each permission. Never prompts."""
    # Input Monitoring is what lets the listen-only tap see key events, so Esc twice depends on it.
    return {"Screen Recording": bool(Q.CGPreflightScreenCaptureAccess()), "Accessibility": bool(AS.AXIsProcessTrusted()),
            "Input Monitoring": bool(Q.CGPreflightListenEventAccess())}


def _pointer() -> tuple[float, float]:
    p = Q.CGEventGetLocation(Q.CGEventCreate(None))
    return p.x, p.y


def _display_under_pointer() -> tuple[int, tuple, float]:
    _, ids, n = Q.CGGetDisplaysWithPoint(_pointer(), 1, None, None)
    did = ids[0] if n else Q.CGMainDisplayID()
    b = Q.CGDisplayBounds(did)
    mode = Q.CGDisplayCopyDisplayMode(did)
    scale = Q.CGDisplayModeGetPixelWidth(mode) / Q.CGDisplayModeGetWidth(mode)
    return did, (b.origin.x, b.origin.y, b.size.width, b.size.height), scale


def pixel_buffer_to_image(pb) -> Image.Image:
    """32BGRA CVPixelBuffer -> RGB PIL image (copied, so the buffer can go back to the pool)."""
    Q.CVPixelBufferLockBaseAddress(pb, Q.kCVPixelBufferLock_ReadOnly)
    w, h, stride = Q.CVPixelBufferGetWidth(pb), Q.CVPixelBufferGetHeight(pb), Q.CVPixelBufferGetBytesPerRow(pb)
    data = bytes(Q.CVPixelBufferGetBaseAddress(pb).as_buffer(stride * h))
    Q.CVPixelBufferUnlockBaseAddress(pb, Q.kCVPixelBufferLock_ReadOnly)
    return Image.frombuffer("RGB", (w, h), data, "raw", "BGRX", stride, 1)


async def _completion(method, *args):
    """Await an Objective-C call whose last argument is a completion handler ending in an NSError."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    def handler(*res):
        err = res[-1]
        if err:
            loop.call_soon_threadsafe(fut.set_exception, RuntimeError(str(err.localizedDescription())))
        else:
            loop.call_soon_threadsafe(fut.set_result, res[0] if len(res) > 1 else None)

    method(*args, handler)
    return await fut


def _ax(el, attr: str):
    err, value = AS.AXUIElementCopyAttributeValue(el, attr, None)
    return None if err else value


def _ax_struct(value, kind):
    if Q.CFGetTypeID(value) == AS.AXValueGetTypeID():
        ok, out = AS.AXValueGetValue(value, kind, None)
        return out if ok else None


_AX_ATTRS = ["AXRole", "AXTitle", "AXDescription", "AXPlaceholderValue", "AXValue", "AXHelp", "AXSubrole", "AXPosition",
             "AXSize", "AXChildren"]


def _ax_node(el) -> dict:
    # One IPC round trip per node instead of nine; failed attributes come back as AXError values.
    err, values = AS.AXUIElementCopyMultipleAttributeValues(el, _AX_ATTRS, 0, None)
    if err:  # the element went away mid-walk
        return {"children": []}
    role, title, desc, placeholder, value, help_, subrole = (v if isinstance(v, str) else None for v in values[:7])
    pos, size, kids = values[7:]
    pos, size = _ax_struct(pos, AS.kAXValueCGPointType), _ax_struct(size, AS.kAXValueCGSizeType)
    return {
        "el": el, "role": role, "title": title, "description": desc, "placeholder": placeholder, "value": value, "help": help_,
        "subrole": subrole, "frame": (pos.x, pos.y, size.width, size.height) if pos and size else None,
        # Closed menus would spend the node budget on hundreds of items nobody can see.
        "children": list(kids) if isinstance(kids, NSArray) and role != "AXMenuBarItem" else [],
    }


def _frontmost_pid() -> int | None:
    """The app with the keyboard: the owner of the frontmost ordinary window, when that app also
    says it is frontmost; None when they disagree (a system alert or a windowless app in front).
    The system-wide AXFocusedApplication failed in every try on this Mac (kAXErrorCannotComplete,
    with a system alert up and with the screen locked), and NSWorkspace.frontmostApplication goes
    stale without a running Cocoa run loop."""
    opts = Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements
    for w in Q.CGWindowListCopyWindowInfo(opts, Q.kCGNullWindowID) or []:  # front to back
        if w["kCGWindowLayer"] == 0:
            pid = int(w["kCGWindowOwnerPID"])
            return pid if _ax(AS.AXUIElementCreateApplication(pid), "AXFrontmost") else None
    return None


def _frontmost():
    """(app element, app name, focused window element or None) via accessibility."""
    if (pid := _frontmost_pid()) is None:
        raise RuntimeError("cannot tell which app is in front (a system alert, or accessibility missing)")
    app = AS.AXUIElementCreateApplication(pid)
    return app, _ax(app, "AXTitle"), _ax(app, "AXFocusedWindow")


def _pid(el) -> int | None:
    err, pid = AS.AXUIElementGetPid(el, None)
    return None if err else pid


def _locked() -> bool:
    return bool((Q.CGSessionCopyCurrentDictionary() or {}).get("CGSSessionScreenIsLocked"))


def windows_of(windows, pid: int | None) -> list:
    """The windows ScreenCaptureKit lists for the process pid, but the overlay's drawing: Sky sees what it drew."""
    return [w for w in windows if w.owningApplication() and w.owningApplication().processID() == pid
            and w.title() != DRAWING_TITLE]


def _owner_at(x: float, y: float) -> int | None:
    """pid of the app a click at the global point would reach, by accessibility's hit test: the
    window list can't tell, as the Dock keeps a transparent window over the whole display."""
    err, el = AS.AXUIElementCopyElementAtPosition(AS.AXUIElementCreateSystemWide(), x, y, None)
    return None if err or el is None else _pid(el)


def _app_name(pid: int | None) -> str | None:
    app = None if pid is None else NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    return app and app.localizedName()


def _installed() -> dict[str, str]:
    """The apps in APP_DIRS (and a folder below, as Utilities) and Finder, by file name and by the name Finder shows
    ("Pages Creator Studio.app" shows as Pages), casefolded -> bundle path."""
    out = {}
    for path in [FINDER, *(p for top in APP_DIRS for pattern in ("*.app", "*/*.app")
                           for p in glob.glob(os.path.join(os.path.expanduser(top), pattern)))]:
        for name in (os.path.basename(path).removesuffix(".app"), NSFileManager.defaultManager().displayNameAtPath_(path)):
            out.setdefault(name.removesuffix(".app").casefold(), path)
    return out


def _app_named(name: str) -> tuple[int | None, str, str]:
    """The app a person calls name: (its pid while it runs, its bundle path, its name as shown). A running one by the
    name its windows show, as NSWorkspace's list of running apps goes stale without a Cocoa run loop (Chrome for
    Testing runs from Playwright's cache, in no app folder); else an installed one."""
    want = " ".join(name.split()).casefold()
    running = {str(w.get("kCGWindowOwnerName", "")).casefold(): int(w["kCGWindowOwnerPID"])
               for w in Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionAll, Q.kCGNullWindowID) or []}
    app = want in running and NSRunningApplication.runningApplicationWithProcessIdentifier_(running[want])
    if app and app.bundleURL():
        return running[want], app.bundleURL().path(), app.localizedName()
    if path := (installed := _installed()).get(want):
        return None, path, NSFileManager.defaultManager().displayNameAtPath_(path).removesuffix(".app")
    close = difflib.get_close_matches(want, [*installed, *running], n=5, cutoff=0.6)
    raise ValueError(f'no app named "{name}"' + (f"; close: {', '.join(close)}" if close else
                                                 " in /Applications, /System/Applications or ~/Applications"))


def _on_voice_page(pid: int) -> bool:
    window = _ax(AS.AXUIElementCreateApplication(pid), "AXFocusedWindow")
    return window is not None and re.match(r"Sky( [-\u2013\u2014] |$)", _ax(window, "AXTitle") or "") is not None


def _is_browser(pid: int) -> bool:
    """The app opens web pages: http is among the URL schemes its Info.plist claims."""
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    bundle = app and app.bundleURL() and NSBundle.bundleWithURL_(app.bundleURL())
    types = (bundle and bundle.objectForInfoDictionaryKey_("CFBundleURLTypes")) or []
    return any("http" in (t.get("CFBundleURLSchemes") or []) for t in types)


PAGE_AX_WAIT_S = 1.5


def _web_ax_on(app) -> None:
    # Chromium and Electron build their web accessibility tree only after a client asks for it:
    # Electron on AXManualAccessibility, Chrome on what VoiceOver sets. Chrome for Testing 161 left
    # its pages out on AXManualAccessibility alone (12-20: no label on any page, no focused field).
    AS.AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
    AS.AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface", True)


def _find(label: str) -> dict:
    app, _, window = _frontmost()
    _web_ax_on(app)
    roots = [r for r in (window, _ax(app, "AXMenuBar")) if r is not None]
    rects = [f for f in (_ax_node(r).get("frame") for r in roots) if f]
    deadline = time.monotonic() + PAGE_AX_WAIT_S
    while True:
        roles = set()
        try:
            return match_element((roles.add(n.get("role")) or n for n in bfs(roots, _ax_node)), label, rects)
        except ValueError:
            # Chrome builds a page's tree a moment after it is first asked for (12-20, Roy's Calendar:
            # only the browser's own labels on the first try, "Next week" found 50 s later).
            if "AXWebArea" in roles or time.monotonic() > deadline or not _is_browser(_frontmost_pid()):
                raise
            time.sleep(0.25)


def _elements() -> list[dict]:
    app, _, window = _frontmost()
    _web_ax_on(app)
    if window is None:
        return []
    out = list_elements(bfs([window], _ax_node, budget_s=LIST_BUDGET_S), _ax_node(window)["frame"])
    if (el := _ax(app, "AXFocusedUIElement")) is not None:
        mark_focused(out, _ax_node(el))
    return out


def _chain(el) -> tuple[list[dict], str | None]:
    """The element and its ancestors up to the window, each with its actions (AXPress = clickable),
    and the CHAIN_TOP role the walk stopped at (None at CHAIN_DEPTH or without a parent)."""
    out = []
    while el is not None and len(out) < CHAIN_DEPTH:
        node = _ax_node(el)
        if not node.get("role") or node["role"] in CHAIN_TOP:
            return out, node.get("role")
        err, actions = AS.AXUIElementCopyActionNames(el, None)
        node["actions"] = list(actions or []) if not err else []
        out.append(node)
        el = _ax(el, "AXParent")
    return out, None


def _chain_at(x: float, y: float) -> tuple[list[dict] | None, str | None, bool] | None:
    """The chain at the point; why the executor must not click there: the page's background, or a browser's
    own toolbar, tab strip or menu bar; and whether the point is on a page. The browser's own controls end at
    its window or app, not at a page (AXWebArea), and are never CHAIN_DEPTH deep."""
    err, el = AS.AXUIElementCopyElementAtPosition(AS.AXUIElementCreateSystemWide(), x, y, None)
    if err or el is None:
        return None
    if (pid := _pid(el)) is not None:
        _web_ax_on(AS.AXUIElementCreateApplication(pid))
    chain, top = _chain(el)
    browser = pid is not None and _is_browser(pid)
    page = top == "AXWebArea" or (browser and len(chain) == CHAIN_DEPTH)
    off = None
    if not chain and top == "AXWebArea":
        off = "nothing clicked: nothing to click there (the page's background); look again"
    elif browser and not page:
        off = "nothing clicked: that is the browser's own toolbar, tabs or menu bar, not the page; use open URL, back or forward"
    return chain or None, off, page


def _focus_chain() -> list[dict]:
    app = _frontmost()[0]
    _web_ax_on(app)
    el = _ax(app, "AXFocusedUIElement")
    if el is None:
        return []
    chain = _chain(el)[0]
    if chain and chain[0]["role"] == "AXComboBox":
        chain[0]["expanded"] = bool(_ax(el, "AXExpanded"))
    return chain


async def _ax_lookup(fn, *args):
    """fn's answer, or None when accessibility fails or a hung app makes it too slow to wait for."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), AX_TIMEOUT_S)
    except Exception:
        return None


def _focused_window_frame():
    window = _frontmost()[2]
    return None if window is None else _ax_node(window).get("frame")


class _StreamOutput(NSObject, protocols=[objc.protocolNamed("SCStreamOutput"), objc.protocolNamed("SCStreamDelegate")]):
    def stream_didOutputSampleBuffer_ofType_(self, stream, sample, kind):
        self.on_sample(sample)

    def stream_didStopWithError_(self, stream, error):
        log.warning("screen capture stopped: %s", error.localizedDescription())
        self.on_stop()


_MOVES = {Q.kCGEventMouseMoved, Q.kCGEventLeftMouseDragged, Q.kCGEventRightMouseDragged, Q.kCGEventScrollWheel}
_TAP_EVENTS = _MOVES | {Q.kCGEventLeftMouseDown, Q.kCGEventRightMouseDown, Q.kCGEventOtherMouseDown, Q.kCGEventKeyDown}


RESTART_TRIES = 30
HIDE_TRIES = 25  # x 0.2 s: the caption's window is up within a second of its process starting


class DesktopBackend:
    """Backend for the real Mac: the display under the pointer at construction time.

    With only_pid (or SKY_DESKTOP_ONLY=<pid>), every click, drag, key and scroll is refused unless that
    app has the keyboard and its window is on top at the point: the agent can then never touch
    another app, the Dock, the menu bar or a system dialog. SKY_DESKTOP_APPS="Google Chrome for Testing,Finder"
    (apps by the names they show) does the same for any of those apps, and launch starts no other."""

    kind = "desktop"
    hide_pid: int | None = None  # the caption over the desktop (sky/overlay.py), set by the computer: no frame shows it

    def __init__(self, only_pid: int | None = None):
        self.only_pid = only_pid or (int(os.environ["SKY_DESKTOP_ONLY"]) if os.environ.get("SKY_DESKTOP_ONLY") else None)
        apps = {" ".join(a.split()).casefold() for a in os.environ.get("SKY_DESKTOP_APPS", "").split(",") if a.strip()}
        self.only_apps = apps or None
        self.display_id, self.display, scale = _display_under_pointer()
        self.frame_size = capture_size(self.display[2], self.display[3], scale)
        self._src = Q.CGEventSourceCreate(Q.kCGEventSourceStateHIDSystemState)
        # Default suppression mutes the user's real mouse for 0.25 s after each event we post.
        Q.CGEventSourceSetLocalEventsSuppressionInterval(self._src, 0.0)
        # A hung app would otherwise block each accessibility call for 6 s.
        AS.AXUIElementSetMessagingTimeout(AS.AXUIElementCreateSystemWide(), 1.0)
        self._esc = DoublePress()
        self._last_move = self._moved_at = 0.0
        self._latest = None
        self._field: tuple | None = None  # the last field typed in or clicked: (screen point, its role and name, when)
        self._capture_stopped = self._closing = False
        self._sample_at = time.time()  # the last sample of any status from ScreenCaptureKit
        self._stall_logged = False
        self._fresh = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()
        self._loop = self._stream = self._output = self._tap = self._tap_loop = self._pump_task = None

    async def start(self, on_frame: OnFrame, on_user_input: OnUserInput) -> None:
        missing = [name for name, ok in permissions().items() if not ok]
        if missing:
            raise RuntimeError(f"missing macOS permission: {', '.join(missing)}. Run: python -m sky.desktop --check")
        self._loop = asyncio.get_running_loop()
        self._on_user_input = on_user_input
        if self.only_pid:
            _web_ax_on(AS.AXUIElementCreateApplication(self.only_pid))

        await self._start_capture()
        self._pump_task = self._loop.create_task(self._pump(on_frame))
        self._start_tap()

    async def _start_capture(self) -> None:
        while True:  # a locked screen lists no display: wait for the unlock instead of dying (12-21)
            content = await _completion(SCK.SCShareableContent.getShareableContentWithCompletionHandler_)
            if display := next((d for d in content.displays() if d.displayID() == self.display_id), None):
                break
            await asyncio.sleep(1)
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(self.frame_size[0])
        cfg.setHeight_(self.frame_size[1])
        cfg.setMinimumFrameInterval_(CMTimeMake(1, CAPTURE_FPS))
        cfg.setPixelFormat_(Q.kCVPixelFormatType_32BGRA)
        cfg.setShowsCursor_(True)
        self._output = _StreamOutput.new()
        self._output.on_sample = self._on_sample
        self._output.on_stop = self._on_capture_stopped
        hidden = windows_of(content.windows(), self.hide_pid)
        flt = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, hidden)
        self._stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(flt, cfg, self._output)
        ok, err = self._stream.addStreamOutput_type_sampleHandlerQueue_error_(self._output, SCK.SCStreamOutputTypeScreen, None, None)
        if not ok:
            raise RuntimeError(f"cannot add stream output: {err}")
        await _completion(self._stream.startCaptureWithCompletionHandler_)
        self._capture_stopped = False
        if self.hide_pid and not hidden:
            self._tasks.add(self._loop.create_task(self._hide_later(display)))

    async def _hide_later(self, display) -> None:
        """Leaves the caption's window out of the frames once it is there: it comes up a moment after capture starts."""
        for _ in range(HIDE_TRIES):
            await asyncio.sleep(0.2)
            content = await _completion(SCK.SCShareableContent.getShareableContentWithCompletionHandler_)
            if hidden := windows_of(content.windows(), self.hide_pid):
                flt = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, hidden)
                with contextlib.suppress(RuntimeError):  # capture stopped meanwhile: its restart leaves the window out
                    await _completion(self._stream.updateContentFilter_completionHandler_, flt)
                return

    def _on_sample(self, sample) -> None:
        # Runs on a ScreenCaptureKit queue. Idle frames (nothing changed) carry no image.
        ts = self._sample_at = time.time()
        info = CMSampleBufferGetSampleAttachmentsArray(sample, False)
        if not info or info[0].get(SCK.SCStreamFrameInfoStatus) != SCK.SCFrameStatusComplete:
            return
        img = pixel_buffer_to_image(CMSampleBufferGetImageBuffer(sample))
        # Clicks are mapped through frame_size, so the image must be exactly that size.
        if img.size != self.frame_size:
            img = img.resize(self.frame_size)
        self._loop.call_soon_threadsafe(self._on_capture, img, ts)

    def _on_capture_stopped(self) -> None:
        self._capture_stopped = True
        self._loop.call_soon_threadsafe(lambda: self._tasks.add(self._loop.create_task(self._restart_capture())))

    async def _restart_capture(self) -> None:
        # The system stops capture now and then ("Failed to find any displays or windows to capture" right
        # after start, Roy 12-20): start it again, or the agent works on blind.
        for _ in range(RESTART_TRIES):
            await asyncio.sleep(1)
            if self._closing:
                return
            try:
                await self._start_capture()
            except (RuntimeError, StopIteration) as e:
                log.warning("screen capture restart failed: %s", e)
                continue
            log.warning("screen capture restarted")
            return

    def _on_capture(self, img: Image.Image, ts: float) -> None:
        self._latest = (img, ts)
        self._fresh.set()

    async def _pump(self, on_frame: OnFrame) -> None:
        """Send a frame when it visibly changed, and at least once a second."""
        await self._fresh.wait()
        sent, sent_at, refine = None, 0.0, False
        while True:
            self._fresh.clear()
            img, ts = self._latest
            thumb, now = luma_thumb(img), time.time()
            if frame_changed(sent, thumb):
                sent, sent_at, refine = thumb, now, True
                await on_frame(Frame(img, capture_ts=ts))
            elif now - sent_at >= (REFINE_S if refine else 1.0) and not self._capture_stopped:
                # Unchanged while capture runs, so the screen still looks like this now. Once capture
                # stopped nothing says so: the agent gets no picture rather than an old one as current.
                if now - self._sample_at > 2.0 and not self._stall_logged:
                    # T7 12-20: no changed frame for the last 15 s of the run, with no stop from the system.
                    log.warning("no capture sample for %.1f s", now - self._sample_at)
                self._stall_logged = now - self._sample_at > 2.0
                sent_at, refine = now, False
                await on_frame(Frame(img, capture_ts=now))
            wait = None if self._capture_stopped else max(0.01, sent_at + (REFINE_S if refine else 1.0) - time.time())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._fresh.wait(), wait)

    def _start_tap(self) -> None:
        mask = 0
        for t in _TAP_EVENTS:
            mask |= Q.CGEventMaskBit(t)
        self._tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask, self._on_tap, None)
        if self._tap is None:
            raise RuntimeError("cannot create the input event tap; grant Accessibility (python -m sky.desktop --check)")
        source = Q.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        ready = threading.Event()

        def run():
            self._tap_loop = Q.CFRunLoopGetCurrent()
            Q.CFRunLoopAddSource(self._tap_loop, source, Q.kCFRunLoopCommonModes)
            Q.CGEventTapEnable(self._tap, True)
            ready.set()
            Q.CFRunLoopRun()

        threading.Thread(target=run, name="desktop-input-tap", daemon=True).start()
        ready.wait()

    def _on_tap(self, proxy, etype, event, refcon):
        # Runs on the tap thread.
        # The system drops slow taps (a Python callback can be slow). close() turning the tap off lands
        # here too, as DisabledByUserInput: no one's input, though it ended each desktop run as one.
        if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
            Q.CGEventTapEnable(self._tap, True)
            return event
        if Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == MAGIC:
            return event
        ts = time.time()
        self.last_input_what = f"event {etype} from pid {Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUnixProcessID)}"
        if etype in _MOVES:
            # A moving mouse fires ~120 events a second; one per 100 ms is plenty to mark a takeover.
            if ts - self._last_move < 0.1:
                return event
            self._last_move = ts
        esc = etype == Q.kCGEventKeyDown and Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode) == KEYCODES["esc"]
        kind = "stop" if esc and self._esc.press(ts) else "input"
        self._loop.call_soon_threadsafe(self._user_input, kind, ts)
        return event

    def _user_input(self, kind: str, ts: float) -> None:
        self._last_input = ts
        task = self._loop.create_task(self._on_user_input(kind, ts))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ---- input ----

    def _post(self, event) -> None:
        Q.CGEventSetIntegerValueField(event, Q.kCGEventSourceUserData, MAGIC)
        Q.CGEventPost(Q.kCGHIDEventTap, event)

    def _mouse(self, kind: int, x: float, y: float, clicks: int = 1) -> None:
        event = Q.CGEventCreateMouseEvent(self._src, kind, (x, y), Q.kCGMouseButtonLeft)
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, clicks)
        self._post(event)

    def _key(self, code: int, down: bool, flags: int = 0, text: str | None = None) -> None:
        event = Q.CGEventCreateKeyboardEvent(self._src, code, down)
        Q.CGEventSetFlags(event, flags)
        if text:
            Q.CGEventKeyboardSetUnicodeString(event, len(text.encode("utf-16-le")) // 2, text)
        self._post(event)

    @property
    def confined(self) -> bool:
        return self.only_pid is not None or self.only_apps is not None

    def _allowed(self, pid: int | None, name: str | None = None) -> bool:
        """Whether this computer may use the app pid (or, not running yet, the app named name)."""
        if self.only_pid is not None and pid != self.only_pid:
            return False
        return self.only_apps is None or ((_app_name(pid) if pid is not None else name) or "").casefold() in self.only_apps

    def _refused(self, pid: int | None, where: str) -> RuntimeError:
        mine = f"; it may use only {', '.join(sorted(self.only_apps))}" if self.only_apps else ""
        return RuntimeError(f"refused: another app ({_app_name(pid) or f'pid {pid}'}) {where}, not one this computer may use{mine}")

    async def _confine(self, point: tuple[float, float] | None = None) -> None:
        # Typed text would go into the lock screen's password field.
        if _locked():
            raise RuntimeError("refused: the screen is locked")
        if not self.confined:
            return
        front, under = await asyncio.to_thread(lambda: (_frontmost_pid(), point and _owner_at(*point)))
        if not self._allowed(front):
            raise self._refused(front, "has the keyboard")
        if point and not self._allowed(under):
            raise self._refused(under, "is under that point")

    def _still_listed(self, cmd: Command, chain: list[dict] | None) -> None:
        """Raises when cmd names a listed element (#ID) that is no longer what its point hits."""
        def same(node: dict) -> bool:
            # A field is the same field by role, name and place: Chrome rebuilds its address bar's accessibility element,
            # so its object never matched (Roy, 12-21 04:41: "Address and search bar" refused 5 times). A button or row
            # keeps the object check: a re-rendered row's same-named button is another row's (verify7).
            # Also any element alone of its role and name on the screen when listed: Chrome's tab strip and Slack rebuild
            # theirs too ("LiveKit - Calendar" tab refused 12 times, Roy 12-21). Named twice or more (a "Move to trash"
            # on each row), the object must be the same.
            ok = {**describe(node), "node": node.get("el")} == {k: cmd.expect.get(k) for k in ("role", "name", "node")} or (
                (cmd.expect.get("role") == "field" or cmd.expect.get("unique"))
                and describe(node) == {k: cmd.expect.get(k) for k in ("role", "name")})
            return ok and node.get("frame") and max(abs(a - b) for a, b in zip(
                screen_to_frame(*center(node["frame"]), self.display, self.frame_size), (cmd.x, cmd.y))) <= 4

        if cmd.expect and not any(same(node) for node in chain or []):
            here = describe(chain[0]) if chain else None
            there = f'; there now: {here["role"] or "something"} "{here["name"]}"' if here else ""
            raise ValueError(f'nothing {"dragged" if cmd.verb == "drag" else "clicked"}: #{cmd.ref} ({cmd.expect["role"]} '
                             f'"{cmd.expect["name"]}") is no longer there{there}; use the newest list')

    async def _move(self, x: float, y: float) -> None:
        # One jump: a glide of 8 steps took 90 ms of every click, and hover effects need only the last.
        self._mouse(Q.kCGEventMouseMoved, x, y)
        self._moved_at = time.time()
        await asyncio.sleep(0.015)

    async def _shown(self) -> Image.Image | None:
        """The screen once the pointer's move has painted (an icon that shows on hover): the first capture from 50 ms
        after it, or else the newest after 0.15 s, which is current, as a capture comes only when the screen changes."""
        for _ in range(10):
            if not self._latest or self._latest[1] >= self._moved_at + 0.05:
                break
            await asyncio.sleep(0.015)
        return self._latest and self._latest[0]

    def _button(self, x: float, y: float, n: int) -> None:
        self._mouse(Q.kCGEventLeftMouseDown, x, y, n)
        self._mouse(Q.kCGEventLeftMouseUp, x, y, n)

    def _press(self, chord: str) -> None:
        mods, key, flags = parse_chord(chord)
        for m in mods:
            self._key(m, True, flags)
        self._key(key, True, flags)
        self._key(key, False, flags)
        for m in reversed(mods):
            self._key(m, False)

    def _check_takeover(self, since: float) -> None:
        # A long line must not keep typing into whatever the user just focused.
        if getattr(self, "_last_input", 0.0) > since:
            raise RuntimeError("interrupted: the user took over")

    async def _type(self, text: str) -> None:
        start = time.time()
        for seg in type_segments(text):
            self._check_takeover(start)
            await self._confine()
            if isinstance(seg, int):
                self._key(seg, True)
                self._key(seg, False)
            else:
                self._key(0, True, text=seg)
                self._key(0, False, text=seg)
            await asyncio.sleep(0.01)

    async def _editable_focus(self) -> list[dict] | None:
        """The focus chain once a text field has it, or as it is after FOCUS_TRIES looks."""
        for _ in range(FOCUS_TRIES):
            focus = await _ax_lookup(_focus_chain)
            if focus and focus[0].get("role") in EDITABLE:
                break
            await asyncio.sleep(FOCUS_WAIT_S)
        return focus

    async def _focus_dropdown(self, node: dict) -> str:
        # Opened, its menu is a window of its own that accessibility and the confinement can't see
        # into (t2: the page's labels went, clicks on the menu were refused, by label and by point).
        await asyncio.to_thread(AS.AXUIElementSetAttributeValue, node["el"], "AXFocused", True)
        return (f'focused the dropdown "{_focus_label([node])}" without opening it; '
                'pick an option with click "<option>" (do not press enter or arrow keys)')

    async def _choose(self, label: str, focus: list[dict], allow: str | None) -> str:
        """Picks the option starting with label in the focused, closed dropdown by typing it, as a
        person can, so its menu never opens."""
        dropdown = _focus_label(focus)
        what = f'choose "{label}" in "{dropdown}"'
        if re.search(RISKY_DESKTOP, fold(label), re.IGNORECASE) and what != allow:
            raise NeedsOK(what)
        await self._confine()
        for ch in label:  # one key each: the page's type-ahead reads key presses, and a longer string comes as committed text
            self._key(0, True, text=ch)
            self._key(0, False, text=ch)
            await asyncio.sleep(0.01)
        shown = None
        for _ in range(FOCUS_TRIES):
            await asyncio.sleep(FOCUS_WAIT_S)
            focus = await _ax_lookup(_focus_chain)
            shown = focus and focus[0].get("value")
            if shown and _norm(shown).startswith(_norm(label)):
                return f'chose "{shown}" in "{dropdown}"'
        raise ValueError(f'no option "{label}" in the dropdown "{dropdown}"; it shows "{shown}"')

    async def _scroll(self, cmd: Command) -> None:
        await self._confine()
        if cmd.ref is not None:
            point = frame_to_screen(cmd.x, cmd.y, self.display, self.frame_size)
            await self._confine(point)
            await self._move(*point)
            self._still_listed(cmd, (await _ax_lookup(_chain_at, *point) or (None,))[0])
        elif frame := await _ax_lookup(_focused_window_frame):
            await self._confine(center(frame))
            self._mouse(Q.kCGEventMouseMoved, *center(frame))
        await self._confine(_pointer())
        step = -100 if cmd.text == "down" else 100
        start = time.time()
        for _ in range(max(1, round(cmd.amount * 5))):
            self._check_takeover(start)
            self._post(Q.CGEventCreateScrollWheelEvent(self._src, Q.kCGScrollEventUnitPixel, 1, step))
            await asyncio.sleep(0.015)

    async def _drag(self, cmd: Command, allow: str | None) -> str:
        """Press at cmd's point, move to (x2, y2) and let go. Where it starts is judged as a click there is, by what is
        there and its name (no picture read: a press that moves away presses nothing); where it lets go as a drop."""
        fw, fh = self.frame_size
        for px, py in ((cmd.x, cmd.y), (cmd.x2, cmd.y2)):
            if not (0 <= px < fw and 0 <= py < fh):
                raise ValueError(f"({px:.0f}, {py:.0f}) is outside the {fw}x{fh} frame")
        a = frame_to_screen(cmd.x, cmd.y, self.display, self.frame_size)
        b = frame_to_screen(cmd.x2, cmd.y2, self.display, self.frame_size)
        await self._confine(a)
        await self._confine(b)
        await self._move(*a)
        here, there = await _ax_lookup(_chain_at, *a), await _ax_lookup(_chain_at, *b)  # None: accessibility failed
        start, off, _ = here or (None, None, False)
        end = there and there[0]
        if off and cmd.source == "fast":
            raise ValueError(off)
        self._still_listed(cmd, start)
        # Pressed and let go inside one control is a click on it, which a click's checks judge (an unnamed icon's look).
        controls = [next((node.get("el") for node in chain or [] if node.get("role") in CLICKABLE), None) for chain in (start, end)]
        if controls[0] is not None and controls[0] == controls[1]:
            raise ValueError("nothing dragged: it starts and ends on the same control, which is a click on it; use click")
        name = " ".join(next(iter(node_labels(start[0])), "").split())[:60] if start else ""
        # Nothing there (a page's empty background, a canvas) is no question; accessibility failing is.
        unknown = "click where accessibility cannot tell what is there"
        risk = drag_risk(f'"{name}"' if named(name) else "", (start and click_risk(start)) if here else unknown,
                         (end and drop_risk(end)) if there else unknown)
        if risk and risk != allow:
            raise NeedsOK(risk)
        await self._drag_path(a, b)
        what = f'#{cmd.ref} {cmd.expect["role"]} "{cmd.expect["name"]}"' if cmd.expect else f"from ({cmd.x:.0f}, {cmd.y:.0f})"
        return f"dragged {what} to ({cmd.x2:.0f}, {cmd.y2:.0f})"

    async def _drag_path(self, a: tuple[float, float], b: tuple[float, float]) -> None:
        start = time.time()
        self._mouse(Q.kCGEventLeftMouseDown, *a)
        try:
            await asyncio.sleep(DRAG_HOLD_S)
            for i in range(1, DRAG_STEPS + 1):
                self._check_takeover(start)
                self._mouse(Q.kCGEventLeftMouseDragged, a[0] + (b[0] - a[0]) * i / DRAG_STEPS, a[1] + (b[1] - a[1]) * i / DRAG_STEPS)
                await asyncio.sleep(DRAG_STEP_S)
        except BaseException:
            # Cut off (a stop, a hold, the user's mouse): it lets go where it started, so nothing lands where no one judged it.
            self._mouse(Q.kCGEventLeftMouseDragged, *a)
            self._mouse(Q.kCGEventLeftMouseUp, *a)
            raise
        self._mouse(Q.kCGEventLeftMouseUp, *b)

    async def _launch(self, name: str) -> str:
        """Starts the app named name, or brings it to the front, and waits up to LAUNCH_WAIT_S for it to be in front.
        Whatever app has the keyboard now: launching one this computer may use is how it gets back to one."""
        if _locked():
            raise RuntimeError("refused: the screen is locked")
        pid, path, shown = await asyncio.to_thread(_app_named, name)
        if self.confined and not self._allowed(pid, shown):
            raise RuntimeError(f'refused: this computer may not use "{shown}"'
                               + (f"; it may use only {', '.join(sorted(self.only_apps))}" if self.only_apps else ""))
        config = NSWorkspaceOpenConfiguration.configuration()
        config.setActivates_(True)
        app = await _completion(NSWorkspace.sharedWorkspace().openApplicationAtURL_configuration_completionHandler_,
                                NSURL.fileURLWithPath_(path), config)
        el = AS.AXUIElementCreateApplication(app.processIdentifier())
        deadline = time.monotonic() + LAUNCH_WAIT_S
        while not (front := await asyncio.to_thread(_ax, el, "AXFrontmost")) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        done = f'brought "{shown}" to the front' if pid is not None else f'launched "{shown}"'
        return done if front else f"{done}, but after {LAUNCH_WAIT_S:g} s it is not in front"

    async def execute(self, cmd: Command, allow: str | None = None) -> str:
        match cmd.verb:
            case "click" | "double":
                count, done = (2, "double-clicked") if cmd.verb == "double" else (1, "clicked")
                if cmd.target is None:
                    fw, fh = self.frame_size
                    if not (0 <= cmd.x < fw and 0 <= cmd.y < fh):
                        raise ValueError(f"({cmd.x:.0f}, {cmd.y:.0f}) is outside the {fw}x{fh} frame")
                    x, y = frame_to_screen(cmd.x, cmd.y, self.display, self.frame_size)
                    what = (f'#{cmd.ref} {cmd.expect["role"]} "{cmd.expect["name"]}"' if cmd.expect
                            else f"at ({cmd.x:.0f}, {cmd.y:.0f})")
                else:
                    try:
                        node = await asyncio.to_thread(_find, cmd.target)
                    except ValueError:
                        focus = await _ax_lookup(_focus_chain)
                        if not focus or focus[0].get("role") != "AXPopUpButton":
                            raise
                        return await self._choose(cmd.target, focus, allow)
                    x, y = center(node["frame"])
                    if node["role"] == "AXPopUpButton":
                        await self._confine((x, y))
                        return await self._focus_dropdown(node)
                    fx, fy = screen_to_frame(x, y, self.display, self.frame_size)
                    what = f'{node["role"]} "{node_labels(node)[0]}" at ({fx:.0f}, {fy:.0f})'
                # Judged on what is under the point once the pointer is there (hover menus open on
                # the move), whatever label the model gave, and again before a double click's second
                # press. The user's yes covers one press.
                await self._confine((x, y))
                await self._move(x, y)
                reading = None
                for n in range(1, count + 1):
                    await self._confine((x, y))
                    chain, off, page = await _ax_lookup(_chain_at, x, y) or (None, None, False)
                    # T7: on an empty page the executor clicked the toolbar's back arrow, and the page was gone; and
                    # a click the user must OK ends its goal. Browser mode refuses both the same way.
                    if off and cmd.source == "fast":
                        raise ValueError(off)
                    if n == 1:
                        self._still_listed(cmd, chain)
                    landed = next((node for node in chain or [] if listed(node)), None)
                    target = (landed or (chain or [{}])[0]).get("el"), screen_to_frame(x, y, self.display, self.frame_size)
                    if n == 1 and not allow:
                        self.held(*target)
                    key = risk = click_risk(chain) if chain else f"click {what}, where accessibility cannot tell what is there"
                    if not risk and not named(describe(landed)["name"] if landed else ""):
                        # No name: its words and looks decide, read once and not on the user's yes.
                        key = "click the icon with no name"
                        if key != allow:
                            icon = any(node.get("role") in LISTED or node.get("role") == "AXImage" for node in chain)
                            if n == 1 and icon:
                                reading = await self.read_icon(*target[1], await self._shown())
                                if nothing_there(reading):
                                    raise ValueError(f'nothing clicked: what is there reads as "{reading}", the pointer or an '
                                                     "empty spot, not a control; look again")
                            why = icon and icon_risk(reading)
                            risk = described_risk(cmd.desc) or (why and f"{key}, {why}")
                            key = risk and key
                    if key and key != allow:
                        e = NeedsOK(risk)
                        e.allow, e.target = key, target
                        raise e
                    allow = None if key else allow
                    if page and chain and chain[0]["role"] == "AXPopUpButton":
                        return await self._focus_dropdown(chain[0])
                    self.clicked_at = target[1]
                    self._button(x, y, n)
                if chain and chain[0].get("role") in EDITABLE:
                    self._field = ((x, y), describe(chain[0]), time.time())
                return f"{done} {what}"
            case "type":
                await self._confine()
                focus = await self._editable_focus()
                back = ""
                if not (focus and focus[0].get("role") in EDITABLE) and (field := self._field) \
                        and time.time() - field[2] < FIELD_BACK_S:
                    self._field = None
                    (x, y), was = field[:2]
                    await self._confine((x, y))
                    chain = (await _ax_lookup(_chain_at, x, y) or (None,))[0]
                    if chain and chain[0].get("role") in EDITABLE and describe(chain[0]) == was:
                        await self._move(x, y)
                        self._button(x, y, 1)
                        focus, back = await self._editable_focus(), f'clicked back into {was["role"]} "{was["name"]}", '
                if (risk := type_risk(cmd.text, focus)) and risk != allow:
                    raise NeedsOK(risk)
                await self._type(cmd.text)
                if frame := focus[0].get("frame"):
                    self._field = (center(frame), describe(focus[0]), time.time())
                return f"{back}typed {len(cmd.text)} chars"
            case "press":
                await self._confine()  # no question about a key that cannot go anywhere
                focus = await _ax_lookup(_focus_chain) if key_needs_focus(cmd.text) else []
                reading = None
                if (button := pressed(cmd.text, focus)) and not named(describe(button)["name"]) and button.get("frame"):
                    reading = await self.read_icon(*screen_to_frame(*center(button["frame"]), self.display, self.frame_size))
                if (risk := key_risk(cmd.text, focus, reading)) and risk != allow:
                    raise NeedsOK(risk)
                self._press(cmd.text)
                return f"pressed {cmd.text}"
            case "scroll":
                await self._scroll(cmd)
                return f"scrolled {cmd.text} {cmd.amount:g}"
            case "drag":
                return await self._drag(cmd, allow)
            case "launch":
                return await self._launch(cmd.target)
            case "open":
                await self._confine()  # a page opened behind the lock screen is still opened
                pid = await asyncio.to_thread(_frontmost_pid)
                if pid is not None and _is_browser(pid):
                    # In the browser on screen, the way a person does it, rather than in the default
                    # browser, which may be another app and window.
                    if await asyncio.to_thread(_on_voice_page, pid):
                        # Typed into this tab, the address would replace the page the user talks on.
                        self._press("cmd+t")
                    self._press("cmd+l")
                    await asyncio.sleep(0.15)  # in full screen the toolbar slides in first
                    await self._type(cmd.target)
                    self._press("delete")  # drops what the address bar's autocomplete added after the caret
                    self._press("enter")
                elif self.confined:
                    raise RuntimeError("refused: the app on screen is no browser, and this computer may not open another")
                elif not NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(cmd.target)):
                    raise RuntimeError(f"could not open {cmd.target}")
                return f"opened {cmd.target}"
            case "back" | "forward":
                await self._confine()
                self._press("cmd+[" if cmd.verb == "back" else "cmd+]")
                return cmd.verb
            case "wait":
                await asyncio.sleep(cmd.amount / 1000)
                return f"waited {cmd.amount:.0f} ms"
        raise ValueError(f"unsupported verb {cmd.verb!r}")

    async def read_icon(self, x: float, y: float, screen: Image.Image | None = None) -> str | None:
        """What a vision model reads the icon at a frame point of screen as; the computer sets it (sky/client.py)."""
        return None

    def held(self, node, xy: tuple[float, float]) -> None:
        """Raises NeedsOK where a click on node (an AX element) at frame point xy is a step held for the user's yes;
        the computer sets it."""

    async def suggests(self) -> str | None:
        """The focused field's name when it suggests as you type (Gmail's To is a combo box), else None."""
        if (chain := await _ax_lookup(_focus_chain)) and chain[0]["role"] == "AXComboBox":
            return _focus_label(chain)

    async def elements(self) -> list[dict]:
        out = []
        for e in await _ax_lookup(_elements) or []:
            x, y, w, h = e["box"]
            (fx, fy), (fx1, fy1) = (screen_to_frame(x, y, self.display, self.frame_size),
                                    screen_to_frame(x + w, y + h, self.display, self.frame_size))
            out.append({**e, "box": (fx, fy, fx1 - fx, fy1 - fy)})
        return out

    async def release(self) -> None:
        """Nothing to do: every down event is followed by its up event in the same synchronous step, so no key or
        button stays held across an await where a takeover could interrupt, but a drag's, which lets go itself."""

    async def state(self) -> dict:
        def app_and_title():
            _, app, window = _frontmost()
            return app, None if window is None else _ax(window, "AXTitle")

        app, title = await asyncio.to_thread(app_and_title)
        x, y = screen_to_frame(*_pointer(), self.display, self.frame_size)
        return {"app": app, "title": title, "pointer": [round(x), round(y)]}

    async def close(self) -> None:
        self._closing = True
        if self._tap is not None:
            Q.CGEventTapEnable(self._tap, False)
            Q.CFMachPortInvalidate(self._tap)
            Q.CFRunLoopStop(self._tap_loop)
        if self._pump_task is not None:
            self._pump_task.cancel()
        if self._stream is not None and not self._capture_stopped:
            # A stream the system stopped never calls this handler back (t4 12-20: the series hung 15 min here).
            with contextlib.suppress(RuntimeError):
                await _completion(self._stream.stopCaptureWithCompletionHandler_)


# ---- self-check ----

_SETTINGS = "x-apple.systempreferences:com.apple.preference.security?"


def _responsible_app() -> str:
    """Path of the app macOS checks permissions against: Terminal, iTerm, Claude Code's own bundle, ..."""
    # Private but read-only libsystem call; it names exactly the process TCC charges, which a parent walk can miss.
    fn = getattr(ctypes.CDLL(None), "responsibility_get_pid_responsible_for_pid", None)
    pid = fn(os.getpid()) if fn else os.getppid()
    path = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return path[: path.index(".app/") + 4] if ".app/" in path else path


def check() -> int:
    perms = permissions()
    for name, ok in perms.items():
        print(f"{name:<18} {'granted' if ok else 'MISSING'}")
    did, (x, y, w, h), scale = _display_under_pointer()
    fw, fh = capture_size(w, h, scale)
    print(f"Display {did} at ({x:.0f}, {y:.0f}): {w:.0f}x{h:.0f} pt @{scale:g}x, frames {fw}x{fh} px")
    if all(perms.values()):
        print("\nDesktop mode is ready.")
        return 0

    app = _responsible_app()
    name = os.path.basename(app).removesuffix(".app")
    if name == "Skydive":
        # Skydive.app runs this on Start (Desktop): macOS shows its own prompts for Skydive, so Roy only clicks Allow.
        if not perms["Screen Recording"]:
            Q.CGRequestScreenCaptureAccess()
        if not perms["Accessibility"]:
            AS.AXIsProcessTrustedWithOptions({AS.kAXTrustedCheckOptionPrompt: True})
        if not perms["Input Monitoring"]:
            Q.CGRequestListenEventAccess()
    panes = {"Screen Recording": ("Screen & System Audio Recording", "Privacy_ScreenCapture"), "Accessibility": ("Accessibility", "Privacy_Accessibility"),
             "Input Monitoring": ("Input Monitoring", "Privacy_ListenEvent")}
    print(f"\nmacOS checks these permissions against the app that launched this process:\n  {name}  ({app})\n\nTo grant them:")
    step = 0
    for perm, ok in perms.items():
        if ok:
            continue
        pane, anchor = panes[perm]
        step += 1
        print(f"  {step}. System Settings > Privacy & Security > {pane}: turn on \"{name}\".")
        print("     If it is not listed, click +, press Cmd+Shift+G, paste the path above and click Open.")
        print(f"     Shortcut: open \"{_SETTINGS}{anchor}\"")
    print(f"  {step + 1}. Quit and reopen the app you run this from ({name}); Screen Recording only takes effect after a restart.")
    print("     Then run again: python -m sky.desktop --check")
    return 1


if __name__ == "__main__":
    if sys.argv[1:] != ["--check"]:
        sys.exit("usage: python -m sky.desktop --check")
    sys.exit(check())
