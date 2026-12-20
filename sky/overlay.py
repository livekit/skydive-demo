"""A caption floating over the whole desktop, for desktop mode, where the voice page's tab hides behind what Sky opens,
and what Sky draws over any app (sky/marks.py).

The computer client (sky/client.py) runs it as `python -m sky.overlay [display id]` and feeds it one JSON object per
line on stdin: {"kind": "sky" | "ask" | "you" | "status", "text": ..., "final": ..., "style": {"color", "size"}},
{"kind": "clear"} (Sky's line goes) or {"kind": "marks", "items": [...]} (all that is drawn now). It quits when stdin
closes. It is a process of its own because AppKit draws only from the main thread's run loop, which the client's
asyncio holds. Its windows never take a click or the keyboard. The desktop backend leaves the caption out of what Sky
sees, but not the drawing: Sky sees what it drew.
"""

from __future__ import annotations

import functools
import json
import math
import sys
import threading
import time

from AppKit import (
    NSAnimationContext, NSAppearance, NSAppearanceNameVibrantDark, NSApplication, NSApplicationActivationPolicyProhibited,
    NSAttributedString, NSBackingStoreBuffered, NSBezierPath, NSColor, NSEdgeInsets, NSFont, NSFontAttributeName,
    NSFontWeightMedium, NSFontWeightRegular, NSFontWeightSemibold, NSForegroundColorAttributeName, NSImage,
    NSImageResizingModeStretch, NSLineBreakByTruncatingHead, NSLineBreakByWordWrapping, NSLineCapStyleRound,
    NSLineJoinStyleRound, NSMakeRect, NSPanel, NSScreen, NSSound, NSStatusWindowLevel, NSStrokeColorAttributeName,
    NSStrokeWidthAttributeName, NSTextField, NSView, NSViewHeightSizable, NSViewWidthSizable,
    NSVisualEffectBlendingModeBehindWindow, NSVisualEffectMaterialHUDWindow, NSVisualEffectStateActive,
    NSVisualEffectView, NSWindowCollectionBehaviorCanJoinAllSpaces, NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSWindowCollectionBehaviorIgnoresCycle, NSWindowCollectionBehaviorStationary, NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)
from PyObjCTools import AppHelper
from Quartz import CABasicAnimation

from . import marks

SHOW_S = 4.0  # a line of Sky's stays this long, plus a second per READ_CPS characters
READ_CPS = 15
ASK_S = 60.0  # the computer's hold for the user's yes lapses after a minute (OK_TTL_S in sky/client.py)
YOU_S = 2.5  # the user's words after their final; an interim with no final (Deepgram drops empty ones) twice that
LINGER_S = 1.0  # "working" outlasts a command this long, so the dot does not flicker between the lines of a task
STOPPED_S = 3.0


class Caption:
    """What the overlay shows at a time, from the messages so far. No AppKit here, so tests can drive it."""

    def __init__(self) -> None:
        self.text, self.ask, self.text_until, self.style = "", False, 0.0, {}
        self.you, self.you_until = "", 0.0
        self.status, self.work_until, self.stopped_until = "listening", 0.0, 0.0

    def feed(self, msg: dict, now: float) -> bool:
        """Takes one message; True when it brings a new question, which chimes once."""
        kind, text = msg.get("kind"), " ".join(str(msg.get("text", "")).split())
        if kind in ("sky", "ask") and text:
            self.ask, self.style = kind == "ask" or text.endswith("?"), msg.get("style") or {}
            # A line the user had restyled stays until the next line or until they have it cleared.
            self.text_until = now + (math.inf if self.style else ASK_S if self.ask else SHOW_S + len(text) / READ_CPS)
            self.text = text
            return self.ask
        if kind == "clear":
            self.text_until = now
        elif kind == "you":
            self.you, self.you_until = text, now + YOU_S * (1 if msg.get("final") else 2)
        elif kind == "status":
            if self.status == "working" and text == "listening":
                self.work_until = now + LINGER_S
            elif text in ("working", "held"):
                self.work_until = self.stopped_until = 0.0
            if text == "stopped":
                self.stopped_until = now + STOPPED_S
            if text in ("working", "stopped") and self.ask:  # the user's yes or stop answered the question
                self.text_until = now
            self.status = text
        return False

    def view(self, now: float) -> dict:
        text = self.text if now < self.text_until else ""
        ask = bool(text) and self.ask
        dot = ("asking" if ask else "stopped" if now < self.stopped_until
               else "working" if self.status == "working" or now < self.work_until else "listening")
        return {"text": text, "ask": ask, "you": self.you if now < self.you_until else "", "dot": dot,
                "note": "" if text else {"working": "Working…", "stopped": "Stopped"}.get(dot, ""),
                "style": self.style if text else {}}


# ---- AppKit ----

DOTS = {"listening": (0.19, 0.82, 0.35), "working": (0.04, 0.52, 1.0), "asking": (1.0, 0.72, 0.16),
        "stopped": (1.0, 0.27, 0.23)}
AMBER = (1.0, 0.8, 0.4)
WHITE = (1.0, 1.0, 1.0)
PAD_X, PAD_Y, DOT, GAP, TEXT_W, RADIUS = 16, 9, 8, 10, 560, 18
LIFT = 14  # above the Dock, or the screen's bottom edge when the Dock hides
IDLE = 24  # the pill with nothing to say: the dot alone


def _rgb(c, a=1.0):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(*c, a)


def _hex(c: str, a=1.0):
    return _rgb([int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)], a)


def _label(size: float, weight: float, lines: int, break_mode) -> NSTextField:
    label = NSTextField.wrappingLabelWithString_("")
    label.setFont_(NSFont.systemFontOfSize_weight_(size, weight))
    label.setMaximumNumberOfLines_(lines)
    label.setLineBreakMode_(break_mode)
    label.cell().setTruncatesLastVisibleLine_(True)
    return label


def _line(label: NSTextField) -> float:
    font = label.font()
    return font.ascender() - font.descender() + font.leading()


def _fit(label: NSTextField, lines: int, width: float = TEXT_W) -> tuple[float, float]:
    size = label.cell().cellSizeForBounds_(NSMakeRect(0, 0, width, 1e4))
    return min(math.ceil(size.width), width), min(math.ceil(size.height), math.ceil(lines * _line(label) + 4))


@functools.cache
def _rounded(radius: float) -> NSImage:
    def draw(rect):
        NSColor.blackColor().set()
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius).fill()
        return True
    image = NSImage.imageWithSize_flipped_drawingHandler_((2 * radius + 1, 2 * radius + 1), False, draw)
    image.setCapInsets_(NSEdgeInsets(radius, radius, radius, radius))
    image.setResizingMode_(NSImageResizingModeStretch)
    return image


def _panel(rect) -> NSPanel:
    """A see-through window over every app and Space that never takes a click, the keyboard or focus."""
    panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        rect, NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel, NSBackingStoreBuffered, False)
    panel.setLevel_(NSStatusWindowLevel)
    panel.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary
                                 | NSWindowCollectionBehaviorFullScreenAuxiliary | NSWindowCollectionBehaviorIgnoresCycle)
    panel.setIgnoresMouseEvents_(True)
    panel.setHidesOnDeactivate_(False)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    return panel


class Ink(NSView):
    """What Sky drew, as strokes (sky/marks.py) in points, top down as the frames are."""
    strokes: list = []

    def isFlipped(self):
        return True

    def drawRect_(self, rect):
        for s in self.strokes:
            if "text" in s:
                font = NSFont.systemFontOfSize_weight_(s["size"], NSFontWeightSemibold)
                x, y = s["at"]
                for i, words in enumerate(s["text"].split("\n")):
                    at = (x, y - (font.ascender() - font.descender()) / 2 + i * 1.2 * s["size"])
                    # A halo around the letters first, then the letters over it: they read on any background.
                    for paint in ({NSStrokeColorAttributeName: _hex(s["halo"]), NSStrokeWidthAttributeName: 16},
                                  {NSForegroundColorAttributeName: _hex(s["color"])}):
                        NSAttributedString.alloc().initWithString_attributes_(
                            words, {NSFontAttributeName: font, **paint}).drawAtPoint_(at)
                continue
            for color, width in ((s["halo"], s["width"] + 3), (s["color"], s["width"])):
                if "ellipse" in s:
                    cx, cy, rx, ry = s["ellipse"]
                    path = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(cx - rx, cy - ry, 2 * rx, 2 * ry))
                else:
                    path = NSBezierPath.bezierPath()
                    path.moveToPoint_(s["line"][0])
                    for pt in s["line"][1:]:
                        path.lineToPoint_(pt)
                path.setLineWidth_(width)
                path.setLineCapStyle_(NSLineCapStyleRound)
                path.setLineJoinStyle_(NSLineJoinStyleRound)
                _hex(color).setStroke()
                path.stroke()


class Overlay:
    def __init__(self, display: int | None) -> None:
        self.caption, self.shown = Caption(), None
        self.screen = next((s for s in NSScreen.screens() if s.deviceDescription()["NSScreenNumber"] == display),
                           NSScreen.mainScreen())
        # Sky's drawings, in a window of their own over the whole display, under the caption.
        self.drawing = _panel(self.screen.frame())
        self.drawing.setTitle_(marks.DRAWING_TITLE)
        self.ink = Ink.alloc().initWithFrame_(NSMakeRect(0, 0, *self.screen.frame().size))
        self.drawing.setContentView_(self.ink)

        panel = self.panel = _panel(NSMakeRect(0, 0, IDLE, IDLE))
        panel.setHasShadow_(True)
        panel.setAppearance_(NSAppearance.appearanceNamed_(NSAppearanceNameVibrantDark))

        pill = self.pill = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, IDLE, IDLE))
        pill.setMaterial_(NSVisualEffectMaterialHUDWindow)
        pill.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        pill.setState_(NSVisualEffectStateActive)
        panel.setContentView_(pill)
        # The blur alone is mid grey over a white page: a dark tint keeps white words readable on anything.
        self.tint = NSView.alloc().initWithFrame_(pill.bounds())
        self.tint.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self.tint.setWantsLayer_(True)
        self.tint.layer().setBackgroundColor_(_rgb((0.06, 0.06, 0.07), 0.55).CGColor())
        self.tint.layer().setBorderWidth_(1)
        self.dot = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, DOT, DOT))
        self.dot.setWantsLayer_(True)
        self.dot.layer().setCornerRadius_(DOT / 2)
        self.text = _label(marks.CAPTION_SIZE, NSFontWeightMedium, 2, NSLineBreakByWordWrapping)
        self.you = _label(13, NSFontWeightRegular, 1, NSLineBreakByTruncatingHead)  # the newest words matter
        self.you.setTextColor_(_rgb(WHITE, 0.55))
        for v in (self.tint, self.dot, self.text, self.you):
            pill.addSubview_(v)
        self.render()
        panel.orderFrontRegardless()

    def take(self, msg: dict) -> None:
        if msg.get("kind") == "marks":
            return self.draw(msg.get("items") or [])
        if self.caption.feed(msg, time.time()) and (sound := NSSound.soundNamed_("Tink")):
            sound.play()
        self.render()

    def draw(self, items: list[dict]) -> None:
        size = self.screen.frame().size
        self.ink.strokes = marks.strokes(items, (size.width, size.height))
        self.ink.setNeedsDisplay_(True)
        if items:
            self.drawing.orderFrontRegardless()
            self.panel.orderFrontRegardless()
        else:
            self.drawing.orderOut_(None)

    def tick(self) -> None:
        self.render()
        AppHelper.callLater(0.25, self.tick)

    def render(self) -> None:
        view = self.caption.view(time.time())
        if view == self.shown:
            return
        fading = self.shown and (self.shown["text"] or self.shown["you"]) and not (view["text"] or view["you"] or view["note"])
        self.shown = view
        if not fading:
            return self.layout(view)

        def fade(ctx):  # the words fade out first, then the pill shrinks to its dot
            ctx.setDuration_(0.35)
            self.text.animator().setAlphaValue_(0)
            self.you.animator().setAlphaValue_(0)
        NSAnimationContext.runAnimationGroup_completionHandler_(fade, lambda: self.layout(self.shown))

    def layout(self, view: dict) -> None:
        words = view["text"] or view["note"]
        size, color = view["style"].get("size", marks.CAPTION_SIZE), view["style"].get("color")
        self.text.setFont_(NSFont.systemFontOfSize_weight_(size, NSFontWeightMedium))
        self.text.setStringValue_(words)
        self.text.setTextColor_(_hex(color) if color else _rgb(AMBER) if view["ask"]
                                else _rgb(WHITE, 0.95 if view["text"] else 0.6))
        self.you.setStringValue_(view["you"])
        grown = max(1.0, size / marks.CAPTION_SIZE)
        width = min(TEXT_W * grown, self.screen.frame().size.width - 2 * (PAD_X + DOT + GAP + LIFT))
        tw, th = _fit(self.text, 2, width) if words else (0, 0)
        yw, yh = _fit(self.you, 1) if view["you"] else (0, 0)
        if words or view["you"]:
            w, h = PAD_X + DOT + GAP + max(tw, yw) + PAD_X, max(PAD_Y + th + (2 if th and yh else 0) + yh + PAD_Y, 36)
            x, top = PAD_X + DOT + GAP, h - PAD_Y
            # Laid out top down: Sky's line, then the user's words; the dot sits beside the first line.
            self.text.setFrame_(NSMakeRect(x - 2, top - th, tw, th))
            self.you.setFrame_(NSMakeRect(x - 2, top - th - (2 if th else 0) - yh, yw, yh))
            self.dot.setFrameOrigin_((PAD_X, top - (_line(self.text) if words else _line(self.you)) / 2 - DOT / 2 - 1))
        else:
            w = h = IDLE
            self.dot.setFrameOrigin_(((IDLE - DOT) / 2, (IDLE - DOT) / 2))
        for v in (self.text, self.you):
            v.setAlphaValue_(1)

        self.dot.layer().setBackgroundColor_(_rgb(DOTS[view["dot"]]).CGColor())
        self.dot.layer().removeAllAnimations()
        if view["dot"] == "working":
            pulse = CABasicAnimation.animationWithKeyPath_("opacity")
            pulse.setFromValue_(1.0)
            pulse.setToValue_(0.3)
            pulse.setDuration_(0.7)
            pulse.setAutoreverses_(True)
            pulse.setRepeatCount_(1e9)
            self.dot.layer().addAnimation_forKey_(pulse, "pulse")
        radius = min(h / 2, RADIUS * grown)
        self.pill.setMaskImage_(_rounded(radius))  # also gives the window's shadow its shape
        self.tint.layer().setCornerRadius_(radius)
        self.tint.layer().setBorderColor_((_rgb(AMBER, 0.6) if view["ask"] else _rgb(WHITE, 0.14)).CGColor())
        self.panel.setAlphaValue_(1 if words or view["you"] else 0.85)

        vf, sf = self.screen.visibleFrame(), self.screen.frame()
        frame = NSMakeRect(round(sf.origin.x + (sf.size.width - w) / 2), vf.origin.y + LIFT, w, h)

        def move(ctx):
            ctx.setDuration_(0.18)
            self.panel.animator().setFrame_display_(frame, True)
        NSAnimationContext.runAnimationGroup_completionHandler_(move, self.panel.invalidateShadow)


def read(lines, overlay) -> None:
    """Hands each message on lines (stdin) to the overlay on the main thread; at their end, the client is gone."""
    for raw in lines:
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        AppHelper.callAfter(overlay.take, msg)
    AppHelper.callAfter(AppHelper.stopEventLoop)


def main() -> None:
    # An accessory app still took "frontmost" from the app in front, so typed keys went nowhere and Sky
    # could not tell which app it works in (sky/desktop.py). A prohibited one never activates.
    NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyProhibited)
    overlay = Overlay(int(sys.argv[1]) if len(sys.argv) > 1 else None)
    threading.Thread(target=read, args=(sys.stdin.buffer, overlay), daemon=True).start()
    overlay.tick()
    AppHelper.runEventLoop(installInterrupt=True)


if __name__ == "__main__":
    main()
