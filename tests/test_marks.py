"""What Sky draws on the screen (sky/marks.py): items checked and named, the board's ids and clears, Sky's line
restyled, the strokes both renderers draw, and in a headless Chromium the layer over the page: it shows, clicks and
the element list go through it, and a new page gets it again."""

from __future__ import annotations

import asyncio
import io
import json
import math

import pytest
from livekit import rtc
from PIL import Image

from sky import marks as m
from sky.browser import BAR, H, W
from sky.protocol import RPC_SHOW
from tests.test_safety import FIRE, Harness


# ---- items ----

@pytest.mark.parametrize("given, hex_", [("red", "#ff3b30"), ("Bright Red", "#ff3b30"), ("#0F0", "#00ff00"),
                                         ("#123abc", "#123abc"), ("grey", "#8e8e93")])
def test_colors_by_name_or_hex(given, hex_):
    assert m.color(given) == hex_


def test_an_unknown_color_says_which_ones_are_known():
    with pytest.raises(ValueError, match="red, orange"):
        m.color("ultraviolet")


def test_each_type_with_its_defaults():
    assert m.item({"type": "text", "text": " Ryan 0 ", "x": 300, "y": 120}, "m1") == {
        "id": "m1", "type": "text", "color": "#000000", "at": [300.0, 120.0], "size": 24.0, "text": "Ryan 0"}
    assert m.item({"type": "check", "x": 1, "y": 2, "id": "done"}, "m2") == {
        "id": "done", "type": "check", "color": "#34c759", "at": [1.0, 2.0], "size": 32.0}
    assert m.item({"type": "circle", "box": [500, 400, 300, 200], "color": "blue", "width": 6}, "m3") == {
        "id": "m3", "type": "circle", "color": "#0a84ff", "box": [300.0, 200.0, 500.0, 400.0], "width": 6.0}
    assert m.item({"type": "arrow", "from": [1, 2], "to": [3, 4]}, "m4") == {
        "id": "m4", "type": "arrow", "color": "#ff3b30", "from": [1.0, 2.0], "to": [3.0, 4.0], "width": 4.0}
    assert m.item({"type": "path", "points": [[0, 0], [10, 5], [20, 0]]}, "m5")["points"] == [[0, 0], [10, 5], [20, 0]]


@pytest.mark.parametrize("given, why", [
    ({"type": "star"}, "needs a type"), ("text", "needs a type"), ({"type": "text", "x": 1, "y": 2}, "needs its text"),
    ({"type": "text", "text": "a", "x": "left", "y": 2}, "must be a number"), ({"type": "check", "x": 1}, "must be a number"),
    ({"type": "rect", "box": [1, 2, 3]}, r"box \[x0, y0, x1, y1\]"), ({"type": "line", "from": [1, 2]}, r"to must be \[x, y\]"),
    ({"type": "path", "points": [[1, 2]]}, "two or more points"), ({"type": "text", "text": "a", "x": 1, "y": 2, "color": "mauve"}, "unknown color")])
def test_a_bad_item_says_what_is_wrong(given, why):
    with pytest.raises(ValueError, match=why):
        m.item(given, "m1")


def test_an_item_described_for_the_model():
    assert m.describe(m.item({"type": "text", "text": "Ryan 0", "x": 300.4, "y": 120}, "m3")) == 'm3 text "Ryan 0" at 300,120'
    assert m.describe(m.item({"type": "circle", "box": [1, 2, 3, 4]}, "c")) == "c circle from 1,2 to 3,4"
    assert m.describe(m.item({"type": "path", "points": [[0, 0], [5, 5], [9, 0]]}, "p")) == "p path from 0,0 to 9,0"


# ---- the board ----

def test_ids_are_given_replaced_and_cleared():
    b = m.Board()
    drawn, gone, errors = b.show([{"type": "text", "text": "Ryan 0", "x": 1, "y": 1, "id": "ryan"},
                                  {"type": "check", "x": 5, "y": 5}], [])
    assert [d["id"] for d in drawn] == ["ryan", "m2"] and gone == errors == []
    b.show([{"type": "text", "text": "Ryan 1", "x": 1, "y": 1, "id": "ryan"}], [])
    assert list(b.items) == ["m2", "ryan"] and b.items["ryan"]["text"] == "Ryan 1"  # the score changed in place
    assert b.show([], ["m2", "nope"])[1] == ["m2"] and list(b.items) == ["ryan"]
    assert b.show([], "all")[1] == ["ryan"] and b.items == {}


def test_a_bad_item_is_left_out_and_the_rest_drawn():
    b = m.Board()
    drawn, _, errors = b.show([{"type": "check", "x": 1, "y": 1}, {"type": "line"}, {"type": "check", "x": 2, "y": 2}], [])
    assert [d["at"] for d in drawn] == [[1, 1], [2, 2]] and errors == ["item 2 not drawn: line's from must be [x, y]"]


def test_clear_comes_before_the_new_items():
    b = m.Board()
    b.show([{"type": "check", "x": 1, "y": 1, "id": "a"}], [])
    drawn, gone, _ = b.show([{"type": "check", "x": 9, "y": 9, "id": "a"}], ["all"])
    assert gone == ["a"] and b.items["a"]["at"] == [9, 9]


def test_skys_line_restyled_keeps_what_was_set_before():
    b = m.Board()
    assert b.say("Yes, I can hear you", None) == {"text": "Yes, I can hear you", "style": {}}
    assert b.say("Yes, I can hear you", {"color": "red"})["style"] == {"color": "#ff3b30"}
    assert b.say("Yes, I can hear you", {"size": 48})["style"] == {"color": "#ff3b30", "size": 48.0}  # still red
    assert b.say("Opening Excalidraw.", {"size": 20})["style"] == {"size": 20.0}  # new words start over
    assert b.say("Opening Excalidraw.", None)["style"] == {}


def test_clearing_the_caption_or_all_takes_skys_line():
    b = m.Board()
    b.say("Yes, I can hear you", {"color": "red"})
    b.show([{"type": "check", "x": 1, "y": 1}], [])
    assert b.show([], ["caption"])[1] == ["caption"] and b.line is None and b.items
    b.say("Hi", None)
    assert b.show([], ["all"])[1] == ["m1", "caption"]


# ---- strokes ----

def test_strokes_land_where_clicks_do():
    """0-1000 of the frame, less what the frame shows above the drawing (the browser's address bar)."""
    text = m.item({"type": "text", "text": "a\nb", "x": 500, "y": 100, "color": "yellow"}, "t")
    [s] = m.strokes([text], (1280, 840), top=40)
    assert s == {"text": "a\nb", "at": [640.0, 44.0], "size": 24.0, "color": "#ffcc00", "halo": "#000000"}


def test_a_circle_fills_its_box_and_a_box_closes():
    circle, rect = (m.item({"type": t, "box": [100, 100, 300, 200]}, t) for t in ("circle", "rect"))
    [c, r] = m.strokes([circle, rect], (1000, 1000))
    assert c["ellipse"] == [200, 150, 100, 50] and c["halo"] == "#ffffff"
    assert r["line"] == [[100, 100], [300, 100], [300, 200], [100, 200], [100, 100]]


def test_an_arrow_has_its_head_at_the_end():
    [shaft, head] = m.strokes([m.item({"type": "arrow", "from": [0, 500], "to": [500, 500]}, "a")], (1000, 1000))
    assert shaft["line"] == [[0, 500], [500, 500]] and head["line"][1] == [500, 500]
    (x1, y1), (x2, y2) = head["line"][0], head["line"][2]
    assert x1 == pytest.approx(x2) and x1 < 500 and y1 - 500 == pytest.approx(500 - y2)
    assert math.dist((x1, y1), (500, 500)) == pytest.approx(16)


def test_a_check_mark_dips_then_rises():
    [s] = m.strokes([m.item({"type": "check", "x": 500, "y": 500, "size": 70}, "c")], (1000, 1000))
    (x0, y0), (x1, y1), (x2, y2) = s["line"]
    assert x0 < x1 < x2 and y1 > y0 > y2 and s["width"] == 10


# ---- in a page ----

@pytest.fixture(scope="module")
def h(tmp_path_factory):
    harness = Harness(tmp_path_factory.mktemp("marks"))
    yield harness
    harness.close()


def show(h, payload: dict, caller: str = "agent-test") -> dict:
    data = rtc.RpcInvocationData(request_id="r", caller_identity=caller, payload=json.dumps(payload), response_timeout=5,
                                 method=RPC_SHOW)
    return json.loads(h.run(h.pc._agent_only(h.pc._rpc_show)(data)))


def pixel(h, x: float, y: float) -> tuple[int, int, int]:
    """The page's color at a point given 0-1000 of the frame, as the screencast paints it."""
    png = h.run(h.page.screenshot())
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel((round(x / 1000 * W), round(y / 1000 * (H + BAR)) - BAR))


def reddish(c) -> bool:
    return c[0] > 200 and c[1] < 120 and c[2] < 120


PAGE = FIRE + '<button id=b style="position:absolute;left:400px;top:300px;width:200px;height:80px" onclick="F(\'clicked\')">Go</button>'


def test_drawn_in_the_page_clicks_go_through_and_a_new_page_gets_it_again(h):
    h.load("marks", PAGE)
    listed = [(e["role"], e["name"]) for e in h.run(h.pc.elements())]
    # A box right over the button: a rect along its edge, and a text across its middle.
    x0, y0, x1, y1 = 400 / W * 1000, (300 + BAR) / (H + BAR) * 1000, 600 / W * 1000, (380 + BAR) / (H + BAR) * 1000
    out = show(h, {"items": [{"type": "rect", "box": [x0, y0, x1, y1], "id": "box"},
                             {"type": "text", "text": "HERE", "x": x0, "y": (y0 + y1) / 2, "size": 40, "color": "red"}]})
    assert out == {"shown": [f"box rect from {x0:.0f},{y0:.0f} to {x1:.0f},{y1:.0f}",
                             f'm2 text "HERE" at {x0:.0f},{(y0 + y1) / 2:.0f}'], "cleared": [], "errors": []}
    assert reddish(pixel(h, (x0 + x1) / 2, y0))
    assert [(e["role"], e["name"]) for e in h.run(h.pc.elements())] == listed
    assert h.act([h.coords("#b")])["status"] == "ok" and h.fired() == ["clicked"]

    h.load("marks2", PAGE)  # a new page
    assert reddish(pixel(h, (x0 + x1) / 2, y0))
    show(h, {"clear": ["all"]})
    assert not reddish(pixel(h, (x0 + x1) / 2, y0))


def test_drawn_on_a_page_with_a_strict_csp_and_trusted_types(h):
    """Google's sites refuse inline styles and HTML set from strings."""
    page = h.tmp / "strict.html"
    page.write_text("<!doctype html><head><meta http-equiv=Content-Security-Policy content=\"default-src 'self'; "
                    "style-src 'self'; require-trusted-types-for 'script'\"></head><body style='background:#fff'>strict")
    h.run(h.page.goto(page.as_uri()))
    h.run(asyncio.sleep(0.2))
    show(h, {"items": [{"type": "rect", "box": [100, 300, 400, 600], "id": "csp"}],
             "clear": ["all"]})
    assert reddish(pixel(h, 250, 300))
    show(h, {"clear": ["all"]})


def test_skys_line_shows_in_the_page_once_restyled_and_goes_when_cleared(h):
    h.load("line", "<body style='background:#fff'>")

    async def line(text, style):
        attrs = {"lk.transcription_final": "true", **({"sky.style": json.dumps(style)} if style else {})}

        class Reader:
            info = type("Info", (), {"attributes": attrs})

            async def read_all(self):
                return text
        await h.pc._caption("sky", Reader())

    def bottom():  # the middle of the line's pill, 24 px above the page's bottom edge, plus half its height
        return pixel(h, 500, (H + BAR - 40) / (H + BAR) * 1000)

    h.run(line("Yes, I can hear you", None))
    assert bottom() == (255, 255, 255)  # a plain line stays on the voice page
    h.run(line("Yes, I can hear you", {"color": "#ff3b30"}))
    assert bottom() != (255, 255, 255)
    h.run(line("Yes, I can hear you", {"size": 48}))
    shown = [json.loads(x) for x in (h.tmp / "client.jsonl").read_text().splitlines() if '"caption"' in x]
    assert [(e["color"] if "color" in e else None, e["size"], e["drawn"]) for e in shown[-3:]] == [
        (None, 15, False), ("#ff3b30", 15, True), ("#ff3b30", 48.0, True)]
    assert show(h, {"clear": ["caption"]})["cleared"] == ["caption"]
    assert bottom() == (255, 255, 255)


def test_only_the_agent_may_draw(h):
    data = rtc.RpcInvocationData(request_id="r", caller_identity="user", payload="{}", response_timeout=5, method=RPC_SHOW)
    with pytest.raises(rtc.RpcError):
        h.run(h.pc._agent_only(h.pc._rpc_show)(data))


def test_the_page_draws_within_a_frame_of_the_call(h):
    h.load("fast", "<body style='background:#fff'>")
    t0 = asyncio.get_event_loop().time()
    show(h, {"items": [{"type": "rect", "box": [100, 100, 400, 400]}]})
    assert asyncio.get_event_loop().time() - t0 < 0.1
