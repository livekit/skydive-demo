"""The scratch "DevDay demo" movie for scene S4: a drawn conference keynote with one close-up of a man on stage
in sunglasses, after the middle, and people on stage without them everywhere else.

    python -m tests.scene_assets.devday_video [out_dir]      # default out/repro/assets

Frames are drawn with PIL and piped to a small Swift encoder (AVFoundation, H.264): ffmpeg is not installed here.
Writes devday_demo.mov and devday_demo.json (every segment's start and end, in seconds) into out_dir; the scene
runner (tests/scenes.py) puts the movie on the Desktop as "Videos/DevDay demo.mov".
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1280, 720, 15
HERE = Path(__file__).parent
FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"
BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
NAME = "devday_demo"

MAYA = {"name": "Maya Chen", "role": "Head of Platform", "skin": (233, 196, 160), "hair": (35, 28, 24), "long": True,
        "shirt": (52, 98, 170), "shades": False}
PRIYA = {"name": "Priya Nair", "role": "Realtime API", "skin": (176, 128, 92), "hair": (25, 20, 18), "long": True,
         "shirt": (190, 70, 60), "shades": False}
LEO = {"name": "Leo Park", "role": "Computer Use", "skin": (226, 184, 150), "hair": (60, 44, 30), "long": False,
       "shirt": (38, 52, 84), "shades": True}
TOM = {"name": "Tom Okafor", "role": "Developer Experience", "skin": (120, 84, 60), "hair": (20, 16, 14), "long": False,
       "shirt": (70, 140, 90), "shades": False}

# (seconds, kind, what): the movie in order. The sunglasses close-up (Leo) runs 4:30-5:00, after the 3:15 middle.
PLAN = [
    (20, "slide", ("DevDay 2026", ["Opening keynote"])),
    (50, "wide", (MAYA, "Welcome to DevDay")),
    (30, "slide", ("Agenda", ["Realtime voice", "Computer use", "Developer tools", "What's next"])),
    (50, "close", MAYA),
    (20, "slide", ("Realtime voice", ["Speech in, speech out", "Under 300 ms to first word"])),
    (50, "wide", (PRIYA, "Realtime voice")),
    (20, "slide", ("Computer use", ["Sees the screen", "Clicks, types, scrolls"])),
    (30, "close", TOM),
    (30, "close", LEO),
    (40, "wide", (TOM, "Developer tools")),
    (30, "close", PRIYA),
    (20, "slide", ("Thank you", ["See you next year"])),
]


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(BOLD if bold else FONT, size)


def gradient(top: tuple, bottom: tuple) -> Image.Image:
    g = Image.new("RGB", (1, H))
    for y in range(H):
        g.putpixel((0, y), tuple(int(a + (b - a) * y / H) for a, b in zip(top, bottom)))
    return g.resize((W, H))


def slide(title: str, bullets: list[str]) -> Image.Image:
    im = gradient((18, 20, 38), (40, 30, 70))
    d = ImageDraw.Draw(im)
    d.text((110, 190), title, font=font(84, True), fill=(255, 255, 255))
    d.rectangle((112, 300, 260, 306), fill=(120, 200, 255))
    for i, b in enumerate(bullets):
        d.text((116, 350 + 64 * i), "•  " + b, font=font(40), fill=(210, 215, 235))
    d.text((110, 650), "DevDay 2026", font=font(24, True), fill=(150, 150, 190))
    return im


def stage(screen_title: str) -> Image.Image:
    im = gradient((8, 8, 16), (30, 26, 40))
    d = ImageDraw.Draw(im, "RGBA")
    d.rectangle((0, 520, W, H), fill=(52, 40, 34))
    d.rectangle((0, 520, W, 528), fill=(90, 70, 58))
    d.rounded_rectangle((300, 60, 980, 440), 8, fill=(24, 30, 60), outline=(70, 80, 120), width=4)
    tw = d.textlength(screen_title, font=font(54, True))
    d.text((640 - tw / 2, 210), screen_title, font=font(54, True), fill=(255, 255, 255))
    d.text((560, 300), "DevDay 2026", font=font(26), fill=(150, 160, 210))
    for x in (120, 640, 1160):  # spotlights
        d.polygon([(x - 20, 0), (x + 20, 0), (x + 160, 560), (x - 160, 560)], fill=(255, 245, 200, 18))
    d.rounded_rectangle((1020, 400, 1120, 560), 6, fill=(60, 60, 70))  # lectern
    d.rectangle((1010, 392, 1130, 404), fill=(80, 80, 92))
    return im


def bokeh() -> Image.Image:
    im = gradient((14, 12, 26), (40, 30, 46))
    d = ImageDraw.Draw(im, "RGBA")
    for i in range(26):
        x, y, r = (i * 397) % W, 60 + (i * 211) % 420, 18 + (i * 37) % 50
        d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 200 - (i % 4) * 30, 120 + (i % 3) * 60, 40))
    d.rounded_rectangle((60, 40, 560, 330), 10, fill=(40, 50, 90, 160))
    return im.filter(ImageFilter.GaussianBlur(10))


def person(d: ImageDraw.ImageDraw, p: dict, cx: float, top: float, s: float, t: float, legs: bool = False) -> None:
    """A presenter facing the camera, head top at (cx, top), s = head width in px. Talks and gestures over t."""
    skin, hair = p["skin"], p["hair"]
    hw, hh = s, s * 1.25
    neck = top + hh
    if legs:
        for side in (-1, 1):
            d.rounded_rectangle((cx + side * s * 0.55 - s * 0.3, neck + s * 2.9, cx + side * s * 0.55 + s * 0.3, neck + s * 5.4),
                                int(s * 0.12), fill=(40, 40, 48))
            d.ellipse((cx + side * s * 0.6 - s * 0.38, neck + s * 5.25, cx + side * s * 0.6 + s * 0.38, neck + s * 5.6), fill=(20, 20, 22))
    # body and arms
    d.rounded_rectangle((cx - s * 1.15, neck + s * 0.25, cx + s * 1.15, neck + s * 3.2), int(s * 0.4), fill=p["shirt"])
    d.polygon([(cx - s * 0.25, neck + s * 0.22), (cx + s * 0.25, neck + s * 0.22), (cx, neck + s * 0.6)], fill=(235, 235, 240))
    lift = math.sin(t * 2.1) * s * 0.35
    for side in (-1, 1):
        sx = cx + side * s * 1.0
        hand = (cx + side * s * 0.55, neck + s * 1.6 - (lift if side == 1 else 0))
        d.line([(sx, neck + s * 0.5), (sx + side * s * 0.25, neck + s * 1.3), hand], fill=p["shirt"], width=int(s * 0.38))
        d.ellipse((hand[0] - s * 0.17, hand[1] - s * 0.17, hand[0] + s * 0.17, hand[1] + s * 0.17), fill=skin)
    d.rectangle((cx - s * 0.18, neck - s * 0.1, cx + s * 0.18, neck + s * 0.3), fill=skin)
    # head
    if p["long"]:
        d.rounded_rectangle((cx - hw * 0.62, top + hh * 0.05, cx + hw * 0.62, top + hh * 1.15), int(s * 0.4), fill=hair)
    d.ellipse((cx - hw * 0.56, top + hh * 0.38, cx - hw * 0.42, top + hh * 0.62), fill=skin)  # ears
    d.ellipse((cx + hw * 0.42, top + hh * 0.38, cx + hw * 0.56, top + hh * 0.62), fill=skin)
    d.ellipse((cx - hw / 2, top, cx + hw / 2, top + hh), fill=skin)
    d.chord((cx - hw * 0.53, top - hh * 0.06, cx + hw * 0.53, top + hh * 0.55), 180, 360, fill=hair)
    ey = top + hh * 0.45
    if p["shades"]:
        for side in (-1, 1):
            ex = cx + side * hw * 0.2
            d.rounded_rectangle((ex - hw * 0.19, ey - hh * 0.07, ex + hw * 0.19, ey + hh * 0.09), int(s * 0.06), fill=(12, 12, 14))
            d.line([(ex - hw * 0.1, ey - hh * 0.03), (ex - hw * 0.02, ey - hh * 0.05)], fill=(120, 140, 170), width=max(2, int(s * 0.02)))
        d.line([(cx - hw * 0.02, ey - hh * 0.02), (cx + hw * 0.02, ey - hh * 0.02)], fill=(12, 12, 14), width=max(2, int(s * 0.03)))
        d.line([(cx - hw * 0.39, ey - hh * 0.03), (cx - hw * 0.5, ey - hh * 0.05)], fill=(12, 12, 14), width=max(2, int(s * 0.03)))
        d.line([(cx + hw * 0.39, ey - hh * 0.03), (cx + hw * 0.5, ey - hh * 0.05)], fill=(12, 12, 14), width=max(2, int(s * 0.03)))
    else:
        blink = (t % 4.0) < 0.12
        for side in (-1, 1):
            ex = cx + side * hw * 0.2
            if blink:
                d.line([(ex - hw * 0.08, ey), (ex + hw * 0.08, ey)], fill=(40, 30, 30), width=max(2, int(s * 0.02)))
            else:
                d.ellipse((ex - hw * 0.09, ey - hh * 0.04, ex + hw * 0.09, ey + hh * 0.04), fill=(250, 250, 250))
                d.ellipse((ex - hw * 0.04, ey - hh * 0.035, ex + hw * 0.04, ey + hh * 0.035), fill=(50, 35, 30))
            d.line([(ex - hw * 0.1, ey - hh * 0.09), (ex + hw * 0.1, ey - hh * 0.1)], fill=hair, width=max(2, int(s * 0.03)))
    d.line([(cx, ey + hh * 0.05), (cx - hw * 0.04, ey + hh * 0.2), (cx + hw * 0.02, ey + hh * 0.21)],
           fill=tuple(int(c * 0.8) for c in skin), width=max(2, int(s * 0.02)))
    mouth = abs(math.sin(t * 9)) * hh * 0.06
    d.ellipse((cx - hw * 0.14, ey + hh * 0.3, cx + hw * 0.14, ey + hh * 0.33 + mouth), fill=(150, 60, 60))


def lower_third(d: ImageDraw.ImageDraw, p: dict) -> None:
    d.rectangle((60, 590, 520, 670), fill=(10, 10, 20, 200))
    d.rectangle((60, 590, 66, 670), fill=(120, 200, 255))
    d.text((84, 598), p["name"], font=font(32, True), fill=(255, 255, 255))
    d.text((84, 636), p["role"], font=font(22), fill=(190, 195, 215))


def frames():
    """(repeat count, RGBA image) for the whole movie, and its segments."""
    segments, t0 = [], 0
    for seconds, kind, what in PLAN:
        seg = {"start": t0, "end": t0 + seconds, "kind": kind}
        if kind == "slide":
            seg["title"] = what[0]
            yield seconds * FPS, slide(*what)
        elif kind == "wide":
            p, title = what
            seg.update(person=p["name"], sunglasses=p["shades"], title=title)
            bg = stage(title)
            for i in range(seconds * FPS):
                t = i / FPS
                im = bg.copy()
                person(ImageDraw.Draw(im, "RGBA"), p, 640 + 330 * math.sin(t / 7), 250, 50, t, legs=True)
                yield 1, im
        else:
            p = what
            seg.update(person=p["name"], sunglasses=p["shades"])
            bg = bokeh()
            for i in range(seconds * FPS):
                t = i / FPS
                im = bg.copy()
                d = ImageDraw.Draw(im, "RGBA")
                person(d, p, 700 + 30 * math.sin(t / 3), 110 + 6 * math.sin(t * 1.3), 250, t)
                lower_third(d, p)
                yield 1, im
        segments.append(seg)
        t0 += seconds
    frames.segments = segments


def main(out_dir: str = "out/repro/assets") -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    encoder = out / "encode"
    if not encoder.exists():
        subprocess.run(["swiftc", "-O", str(HERE / "encode.swift"), "-o", str(encoder)], check=True)
    movie = out / f"{NAME}.mov"
    enc = subprocess.Popen([str(encoder), str(movie), str(W), str(H), str(FPS)], stdin=subprocess.PIPE)
    for n, im in frames():
        enc.stdin.write(struct.pack("<I", n) + im.convert("RGBA").tobytes("raw", "BGRA"))
    enc.stdin.close()
    if enc.wait():
        sys.exit("encoder failed")
    shades = next(s for s in frames.segments if s.get("sunglasses"))
    (out / f"{NAME}.json").write_text(json.dumps({
        "file": movie.name, "duration": frames.segments[-1]["end"], "fps": FPS, "size": [W, H],
        "sunglasses": [shades["start"], shades["end"]], "segments": frames.segments}, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
