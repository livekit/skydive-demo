"""Permission-free parts of the desktop backend. Nothing here posts events, captures the screen or reads AX."""

import asyncio
import threading
import time
from types import SimpleNamespace

import ApplicationServices as AS
import CoreMedia as CM
import pytest
import Quartz as Q
import ScreenCaptureKit as SCK
from Foundation import NSArray
from PIL import Image, ImageDraw

from sky import desktop as d
from sky.backend import NeedsOK
from sky.protocol import parse_line

CMD, SHIFT, CTRL, ALT = Q.kCGEventFlagMaskCommand, Q.kCGEventFlagMaskShift, Q.kCGEventFlagMaskControl, Q.kCGEventFlagMaskAlternate


# ---- keys ----

@pytest.mark.parametrize("char,code", [("a", 0), ("s", 1), ("z", 6), ("b", 11), ("t", 17), ("1", 18), ("5", 23), ("0", 29),
                                       ("]", 30), ("o", 31), ("[", 33), ("l", 37), ("k", 40), ("n", 45), ("m", 46), (".", 47), ("`", 50)])
def test_ansi_keycodes(char, code):
    assert d.KEYCODES[char] == code


@pytest.mark.parametrize("chord,expected", [
    ("enter", ([], 36, 0)),
    ("Return", ([], 36, 0)),
    ("cmd+l", ([55], 37, CMD)),
    ("Command+L", ([55], 37, CMD)),
    ("cmd+shift+t", ([55, 56], 17, CMD | SHIFT)),
    ("ctrl+a", ([59], 0, CTRL)),
    ("option+left", ([58], 123, ALT)),
    ("alt+ArrowDown", ([58], 125, ALT)),
    ("shift+tab", ([56], 48, SHIFT)),
    ("meta+[", ([55], 33, CMD)),
    ("cmd+]", ([55], 30, CMD)),
    ("PageDown", ([], 121, 0)),
    ("page_up", ([], 116, 0)),
    ("F5", ([], 96, 0)),
    ("f12", ([], 111, 0)),
    ("esc", ([], 53, 0)),
    ("Escape", ([], 53, 0)),
    ("backspace", ([], 51, 0)),
    ("delete", ([], 117, 0)),
    ("space", ([], 49, 0)),
    ("home", ([], 115, 0)),
    ("end", ([], 119, 0)),
    ("9", ([], 25, 0)),
    ("#", ([56], 20, SHIFT)),  # Gmail's delete, as a US keyboard types it
    ("shift+#", ([56], 20, SHIFT)),
])
def test_parse_chord(chord, expected):
    assert d.parse_chord(chord) == expected


@pytest.mark.parametrize("chord", ["hyper+a", "cmd+nope", "f13", "", "cmd+"])
def test_parse_chord_rejects(chord):
    with pytest.raises(ValueError):
        d.parse_chord(chord)


def test_type_segments():
    assert d.type_segments("hello") == ["hello"]
    assert [len(s) for s in d.type_segments("a" * 45)] == [20, 20, 5]
    assert d.type_segments("a\nb\tc") == ["a", 36, "b", 48, "c"]
    assert d.type_segments("\n") == [36]
    # Astral characters take two UTF-16 units, so ten fit in a 20-unit chunk.
    assert d.type_segments("😀" * 11) == ["😀" * 10, "😀"]
    assert d.type_segments("a" + "😀" * 10) == ["a" + "😀" * 9, "😀"]
    assert "".join(d.type_segments("Grüße, 世界!")) == "Grüße, 世界!"


# ---- coordinates ----

def test_capture_size():
    assert d.capture_size(1312, 848, 2) == (1280, 827)  # this Mac: Retina, downscaled
    assert d.capture_size(1920, 1080, 1) == (1280, 720)
    assert d.capture_size(1024, 640, 1) == (1024, 640)  # never upscaled
    assert d.capture_size(1024, 640, 2) == (1280, 800)  # Retina pixels > points
    assert d.capture_size(800, 1280, 1) == (800, 1280)  # portrait


def test_frame_to_screen_retina():
    display, frame = (0, 0, 1312, 848), d.capture_size(1312, 848, 2)
    assert d.frame_to_screen(0, 0, display, frame) == (0, 0)
    x, y = d.frame_to_screen(640, 413.5, display, frame)
    assert x == pytest.approx(656) and y == pytest.approx(424)
    x, y = d.frame_to_screen(*frame, display, frame)
    assert (x, y) == pytest.approx((1312, 848))


def test_frame_to_screen_small_retina_display_upsamples_points():
    # 1024x640 pt @2x gives a 1280x800 frame: frame pixels are smaller than points.
    display, frame = (0, 0, 1024, 640), (1280, 800)
    assert d.frame_to_screen(1280, 800, display, frame) == (1024, 640)
    assert d.frame_to_screen(100, 100, display, frame) == (80, 80)


def test_frame_to_screen_secondary_display_with_offset():
    display = (-1920, -200, 1920, 1080)
    frame = d.capture_size(1920, 1080, 1)
    assert d.frame_to_screen(640, 360, display, frame) == (-960, 340)


def test_screen_frame_roundtrip():
    display, frame = (1312, -100, 2560, 1440), d.capture_size(2560, 1440, 2)
    for fx, fy in [(0, 0), (17, 900), (1279, 719), (640.5, 360.25)]:
        sx, sy = d.frame_to_screen(fx, fy, display, frame)
        assert d.screen_to_frame(sx, sy, display, frame) == pytest.approx((fx, fy))


# ---- change gating ----

def _page(text_at=None):
    img = Image.new("RGB", (1280, 827), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 100, 600, 130), fill=(30, 30, 30))
    if text_at:
        x, y = text_at
        draw.rectangle((x, y, x + 6, y + 9), fill="black")  # roughly one typed glyph
    return img


def test_first_frame_counts_as_changed():
    assert d.frame_changed(None, d.luma_thumb(_page()))


def test_identical_frames_are_unchanged():
    assert not d.frame_changed(d.luma_thumb(_page()), d.luma_thumb(_page()))


def test_one_typed_glyph_is_a_change():
    assert d.frame_changed(d.luma_thumb(_page()), d.luma_thumb(_page(text_at=(700, 400))))


def test_faint_noise_is_not_a_change():
    a = _page()
    b = Image.eval(a, lambda v: max(0, v - 3))
    assert not d.frame_changed(d.luma_thumb(a), d.luma_thumb(b))


def test_page_switch_is_a_change():
    assert d.frame_changed(d.luma_thumb(_page()), d.luma_thumb(Image.new("RGB", (1280, 827), "navy")))


def test_pixel_buffer_to_image():
    # A real CVPixelBuffer, as ScreenCaptureKit hands over, with row padding.
    err, pb = Q.CVPixelBufferCreate(None, 7, 3, Q.kCVPixelFormatType_32BGRA, None, None)
    assert err == 0
    Q.CVPixelBufferLockBaseAddress(pb, 0)
    stride = Q.CVPixelBufferGetBytesPerRow(pb)
    buf = Q.CVPixelBufferGetBaseAddress(pb).as_buffer(stride * 3)
    buf[0:4] = bytes([10, 20, 30, 255])  # B G R A at (0, 0)
    buf[stride + 8:stride + 12] = bytes([200, 100, 50, 255])  # at (2, 1)
    Q.CVPixelBufferUnlockBaseAddress(pb, 0)
    img = d.pixel_buffer_to_image(pb)
    assert img.mode == "RGB" and img.size == (7, 3)
    assert img.getpixel((0, 0)) == (30, 20, 10)
    assert img.getpixel((2, 1)) == (50, 100, 200)


# ---- Esc twice ----

def test_double_press():
    esc = d.DoublePress(1.0)
    assert not esc.press(10.0)
    assert esc.press(10.6)
    assert not esc.press(10.8)  # third press starts over
    assert esc.press(11.5)
    assert not esc.press(20.0)
    assert not esc.press(21.2)  # too slow
    assert esc.press(22.0)


# ---- accessibility matching ----

WINDOW = (0, 0, 1000, 800)
MENUBAR = (0, 0, 1312, 24)


def n(role, frame=(10, 10, 50, 20), children=(), **labels):
    return {"role": role, "frame": frame, "children": list(children), **labels}


def tree():
    return n("AXWindow", WINDOW, title="WebRTC - Wikipedia", children=[
        n("AXToolbar", children=[
            n("AXButton", (10, 40, 30, 30), description="Back"),
            n("AXTextField", (100, 40, 400, 30), placeholder="Search Wikipedia", value="WebRTC"),
        ]),
        n("AXGroup", children=[
            n("AXStaticText", (50, 100, 80, 20), value="WebRTC"),
            n("AXHeading", (50, 130, 200, 30), title="Search"),
            n("AXGroup", children=[
                n("AXLink", (50, 200, 80, 20), title="WebRTC"),
                n("AXLink", (50, 2000, 80, 20), title="Footer link"),
                n("AXLink", (50, 3000, 80, 20), title="Log in"),
                n("AXButton", (900, 10, 60, 20), title="Log in"),
                n("AXButton", (0, 0, 0, 0), title="Hidden"),
                n("AXCheckBox", (50, 300, 20, 20), help="Remember me"),
            ]),
        ]),
    ])


def menubar():
    return n("AXMenuBar", MENUBAR, children=[n("AXMenuBarItem", (40, 0, 30, 24), title="Edit")])


def find(label, roots=None):
    return d.match_element(d.bfs(roots or [tree()], lambda x: x), label, [WINDOW, MENUBAR])


def test_match_placeholder_case_insensitive():
    assert find("search wikipedia")["role"] == "AXTextField"


def test_match_interactive_beats_shallower_static_text_and_field_value():
    node = find("WebRTC")
    assert node["role"] == "AXLink" and node["frame"][1] == 200


def test_match_description():
    assert find("back")["role"] == "AXButton"


def test_match_help():
    assert find("remember me")["role"] == "AXCheckBox"


def test_match_exact_beats_substring():
    assert find("Search")["role"] == "AXHeading"  # not the "Search Wikipedia" field


def test_no_match_inside_a_label():
    with pytest.raises(ValueError, match="no element labeled"):
        find("wiki")


def test_match_whitespace_insensitive():
    assert find("  log   IN ")["frame"][0] == 900


def test_visible_beats_offscreen_even_earlier_in_bfs():
    assert find("Log in")["role"] == "AXButton"


def test_offscreen_only_asks_to_scroll():
    with pytest.raises(ValueError, match="scroll"):
        find("Footer link")


def test_zero_size_is_not_clickable():
    with pytest.raises(ValueError, match="scroll"):
        find("Hidden")


def test_no_match_lists_close_visible_labels():
    with pytest.raises(ValueError) as e:
        find("Serch Wikipedia")
    msg = str(e.value)
    assert '"Search Wikipedia"' in msg and '"Footer link"' not in msg
    assert msg.count('"') <= 2 * 11  # the label plus at most 10 candidates


def test_containers_are_no_targets():
    page = n("AXWindow", WINDOW, title="WebRTC - Wikipedia - Chrome", children=[
        n("AXWebArea", WINDOW, title="WebRTC - Wikipedia", children=[
            n("AXGroup", (100, 300, 800, 400), description="WebRTC", children=[  # the article, labeled by its heading
                n("AXLink", (480, 490, 40, 20), title="Opera"),
            ]),
            n("AXHeading", (20, 60, 200, 30), title="WebRTC"),
            n("AXGroup", (20, 700, 100, 30), title="Start"),  # a clickable box with no element inside
        ]),
    ])
    assert find("WebRTC", roots=[page])["role"] == "AXHeading"
    with pytest.raises(ValueError, match="no element"):
        find("Chrome", roots=[page])
    assert find("Start", roots=[page])["role"] == "AXGroup"


def test_menu_bar_searched_after_window():
    assert find("edit", roots=[tree(), menubar()])["role"] == "AXMenuBarItem"


def test_empty_tree_error_says_so():
    with pytest.raises(ValueError, match="no labels"):
        d.match_element(iter([]), "Search", [WINDOW])


def test_bfs_order_and_limits():
    t = tree()
    roles = [x["role"] for x in d.bfs([t], lambda x: x)]
    assert roles[:3] == ["AXWindow", "AXToolbar", "AXGroup"]
    assert len(roles) == 14
    assert len(list(d.bfs([t], lambda x: x, max_nodes=4))) == 4
    assert list(d.bfs([t], lambda x: x, budget_s=0)) == []
    # Roots are walked one after another, sharing the node budget.
    both = [x["role"] for x in d.bfs([t, menubar()], lambda x: x, max_nodes=15)]
    assert both[-1] == "AXMenuBar"


# ---- takeover tap callback, fed synthetic (never posted) events ----

class FakeLoop:
    def __init__(self):
        self.calls = []

    def call_soon_threadsafe(self, fn, *args):
        self.calls.append(args)


@pytest.fixture
def backend():
    b = d.DesktopBackend()
    b._loop = FakeLoop()
    return b


def key(code, ours=False):
    ev = Q.CGEventCreateKeyboardEvent(None, code, True)
    if ours:
        Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, d.MAGIC)
    return ev


def move(ours=False):
    ev = Q.CGEventCreateMouseEvent(None, Q.kCGEventMouseMoved, (5, 5), Q.kCGMouseButtonLeft)
    if ours:
        Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, d.MAGIC)
    return ev


def test_tap_ignores_our_own_events(backend):
    backend._on_tap(None, Q.kCGEventKeyDown, key(53, ours=True), None)
    backend._on_tap(None, Q.kCGEventMouseMoved, move(ours=True), None)
    assert backend._loop.calls == []


def test_tap_reports_user_input_and_esc_twice(backend):
    backend._on_tap(None, Q.kCGEventKeyDown, key(0), None)
    backend._on_tap(None, Q.kCGEventKeyDown, key(53), None)
    backend._on_tap(None, Q.kCGEventKeyDown, key(53), None)
    assert [k for k, _ in backend._loop.calls] == ["input", "input", "stop"]


def test_tap_throttles_mouse_moves(backend):
    for _ in range(50):
        backend._on_tap(None, Q.kCGEventMouseMoved, move(), None)
    backend._on_tap(None, Q.kCGEventLeftMouseDown, move(), None)
    assert [k for k, _ in backend._loop.calls] == ["input", "input"]


def test_tap_returns_event_unchanged(backend):
    ev = key(0)
    assert backend._on_tap(None, Q.kCGEventKeyDown, ev, None) is ev


@pytest.mark.parametrize("etype", [Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput])
def test_tap_reenables_and_reports_nothing_when_disabled(backend, monkeypatch, etype):
    # DisabledByUserInput came at every close() on 12-20 and was logged as "event 4294967295", a takeover
    enabled = []
    monkeypatch.setattr(d.Q, "CGEventTapEnable", lambda tap, on: enabled.append(on))
    backend._on_tap(None, etype, None, None)
    assert enabled == [True] and backend._loop.calls == []


# ---- capture path, fed synthetic ScreenCaptureKit sample buffers ----

def sample(status, size=(1280, 827)):
    _, pb = Q.CVPixelBufferCreate(None, *size, Q.kCVPixelFormatType_32BGRA, None, None)
    _, fmt = CM.CMVideoFormatDescriptionCreateForImageBuffer(None, pb, None)
    timing = CM.CMSampleTimingInfo(CM.kCMTimeInvalid, CM.CMTimeMake(0, 1), CM.kCMTimeInvalid)
    _, sb = CM.CMSampleBufferCreateForImageBuffer(None, pb, True, None, None, fmt, timing, None)
    CM.CMSampleBufferGetSampleAttachmentsArray(sb, True)[0][SCK.SCStreamFrameInfoStatus] = status
    return sb


def test_on_sample_forwards_complete_frames_only(backend):
    backend.frame_size = (1280, 827)
    backend._on_sample(sample(SCK.SCFrameStatusIdle))
    assert backend._loop.calls == []
    backend._on_sample(sample(SCK.SCFrameStatusComplete))
    (img, ts), = backend._loop.calls
    assert img.mode == "RGB" and img.size == (1280, 827) and abs(ts - time.time()) < 1


def test_on_sample_forces_frame_size(backend):
    backend.frame_size = (1280, 827)
    backend._on_sample(sample(SCK.SCFrameStatusComplete, size=(1282, 828)))
    assert backend._loop.calls[0][0].size == (1280, 827)


def test_pump_sends_changes_again_once_then_a_heartbeat(backend):
    sent = []

    async def on_frame(frame):
        sent.append((frame.image.getpixel((0, 0)), frame.capture_ts))

    async def run():
        pump = asyncio.create_task(backend._pump(on_frame))
        white, black = Image.new("RGB", (64, 64), "white"), Image.new("RGB", (64, 64), "black")
        backend._on_capture(white, 1.0)
        await asyncio.sleep(0.05)
        backend._on_capture(white.copy(), 2.0)  # unchanged: not sent yet
        await asyncio.sleep(0.05)
        backend._on_capture(black, 3.0)  # changed: sent at once with its capture time
        await asyncio.sleep(0.05)
        assert [ts for _, ts in sent] == [1.0, 3.0]
        await asyncio.sleep(0.1)  # sent again once, as the screen now: the executor skips frames before its click settled
        assert len(sent) == 3 and sent[2][0] == (0, 0, 0) and sent[2][1] > 3.0
        await asyncio.sleep(0.5)
        assert len(sent) == 3
        await asyncio.sleep(0.6)  # quiet screen: resent with a fresh timestamp each second
        assert len(sent) == 4
        backend._on_capture_stopped()
        await asyncio.sleep(1.1)  # capture stopped: the old picture is not passed off as the screen now
        pump.cancel()

    asyncio.run(run())
    assert len(sent) == 4


def test_close_after_the_system_stopped_capture_does_not_wait_for_it(backend):
    backend._stream = SimpleNamespace(stopCaptureWithCompletionHandler_=lambda handler: None)  # never calls back
    backend._on_capture_stopped()
    asyncio.run(asyncio.wait_for(backend.close(), 1))


def test_completion_bridges_objc_handlers():
    def ok_method(arg, handler):
        threading.Thread(target=handler, args=(arg * 2, None)).start()

    class Err:
        def localizedDescription(self):
            return "denied"

    def err_method(handler):
        threading.Thread(target=handler, args=(Err(),)).start()

    assert asyncio.run(d._completion(ok_method, 21)) == 42
    with pytest.raises(RuntimeError, match="denied"):
        asyncio.run(d._completion(err_method))


# ---- AX node decoding, with the IPC call faked ----

def test_ax_node_decodes_values(monkeypatch):
    err_value = AS.AXValueCreate(AS.kAXValueAXErrorType, -25205)
    values = ["AXButton", err_value, "Back", err_value, 1, err_value, "AXCloseButton",
              AS.AXValueCreate(AS.kAXValueCGPointType, Q.CGPoint(10, 20)),
              AS.AXValueCreate(AS.kAXValueCGSizeType, Q.CGSize(30, 40)),
              NSArray.arrayWithArray_(["kid1", "kid2"])]
    monkeypatch.setattr(d.AS, "AXUIElementCopyMultipleAttributeValues", lambda el, attrs, opts, out: (0, values))
    node = d._ax_node("el")
    assert node == {"el": "el", "role": "AXButton", "title": None, "description": "Back", "placeholder": None, "value": None,
                    "help": None, "subrole": "AXCloseButton", "frame": (10, 20, 30, 40), "children": ["kid1", "kid2"]}


def test_ax_node_missing_frame_and_closed_menus(monkeypatch):
    err_value = AS.AXValueCreate(AS.kAXValueAXErrorType, -25205)
    values = ["AXMenuBarItem", "Edit", err_value, err_value, err_value, err_value, err_value, err_value, err_value,
              NSArray.arrayWithArray_(["menu"])]
    monkeypatch.setattr(d.AS, "AXUIElementCopyMultipleAttributeValues", lambda el, attrs, opts, out: (0, values))
    node = d._ax_node("el")
    assert node["frame"] is None and node["children"] == [] and node["title"] == "Edit"
    monkeypatch.setattr(d.AS, "AXUIElementCopyMultipleAttributeValues", lambda el, attrs, opts, out: (-25202, None))
    assert d._ax_node("gone") == {"children": []}


# ---- execute paths that post nothing ----

def test_click_outside_frame_is_refused_before_any_input(backend, monkeypatch):
    monkeypatch.setattr(d.Q, "CGEventPost", lambda *a: pytest.fail("posted an event"))
    backend.frame_size = (1280, 827)
    with pytest.raises(ValueError, match="outside the 1280x827 frame"):
        asyncio.run(backend.execute(parse_line("click 1400 10")))


def test_wait(backend):
    t = time.monotonic()
    assert asyncio.run(backend.execute(parse_line("wait 50"))) == "waited 50 ms"
    assert time.monotonic() - t >= 0.05


def test_permissions_never_prompt_and_report_bools():
    assert set(d.permissions()) == {"Screen Recording", "Accessibility", "Input Monitoring"}
    assert all(isinstance(v, bool) for v in d.permissions().values())


# ---- what needs the user's yes ----

def chain(*nodes):
    return [dict(node) for node in nodes]


BUTTON = {"role": "AXButton", "actions": ["AXPress"]}


@pytest.mark.parametrize("nodes,risky", [
    ([{**BUTTON, "title": "Send"}], True),
    ([{**BUTTON, "description": "Submit registration"}], True),
    ([{**BUTTON, "title": "Confirm and pay now"}], True),  # any length of name counts
    ([{"role": "AXLink", "title": "Order of the Garter"}], True),
    ([{"role": "AXTextField", "title": "Delete reason"}], False),  # clicking a field only focuses it
    ([{**BUTTON, "title": "Search"}], False),
    ([{"role": "AXMenuItem", "title": "Move to Trash"}], True),
    ([{"role": "AXMenuItem", "title": "Empty Trash…"}], True),
    ([{"role": "AXButton", "title": "Don’t Save"}], True),
    ([{"role": "AXButton", "title": "Don't Save"}], True),
    ([{"role": "AXMenuItem", "title": "Quit Safari"}], True),
    ([{"role": "AXButton", "title": "Erase"}], True),
    ([{"role": "AXButton", "title": "Sign Out"}], True),
    ([{"role": "AXButton", "title": "Unsubscribe"}], True),
    ([{"role": "AXButton", "title": "Replace"}], True),  # Finder: overwrite the file already there
    ([{"role": "AXButton", "title": "Reply"}], True),  # posts in the user's name
    ([{"role": "AXButton", "title": "Details"}], False),
    ([{"role": "AXStaticText", "value": "Delete"}, {"role": "AXGroup"}], True),  # what is under the point counts
    ([{"role": "AXImage"}, {**BUTTON, "description": "Delete message"}], True),  # an icon in a delete button
    ([{"role": "AXStaticText", "value": "Report"}, {"role": "AXGroup", "title": "Post", "actions": ["AXPress"]}], True),
    ([{"role": "AXStaticText", "value": "Details"}, {"role": "AXGroup", "title": "Posts"}], False),  # not clickable
    ([{"role": "AXStaticText", "value": "Posting guide"}], False),
    # what a label reads as: a Cyrillic е, an invisible separator, full-width letters
    ([{**BUTTON, "title": "D\u0435lete"}], True),
    ([{**BUTTON, "title": "Del\u2063ete"}], True),
    ([{**BUTTON, "title": "Ｄｅｌｅｔｅ"}], True),
    # everyday verbs as hard to undo as a submit
    ([{**BUTTON, "title": "Merge pull request"}], True),
    ([{**BUTTON, "title": "Approve"}], True),
    ([{**BUTTON, "title": "Sell 10 shares"}], True),
    ([{**BUTTON, "title": "Empty Bin"}], True),
    ([{**BUTTON, "title": "Tips"}], False),
])
def test_click_risk(nodes, risky):
    assert bool(d.click_risk(chain(*nodes))) == risky


FIELD = {"role": "AXTextField", "title": "Name"}
SEARCH = {"role": "AXTextField", "subrole": "AXSearchField", "description": "Search Wikipedia"}
LANDMARK = {"role": "AXGroup", "subrole": "AXLandmarkSearch"}


@pytest.mark.parametrize("chord,focus,risky", [
    ("enter", [SEARCH], False),
    ("return", [{"role": "AXComboBox", "description": "Search"}, {"role": "AXGroup"}, LANDMARK], False),
    ("enter", [{"role": "AXSearchField"}], False),
    # Roy (12-21): Enter in a field picks, searches or moves on; only a message box or cmd+Enter sends.
    ("enter", [FIELD], False),
    ("cmd+enter", [{"role": "AXTextArea", "description": "Message"}], True),
    ("shift+enter", [FIELD], False),
    ("enter", [{"role": "AXComboBox", "description": "To"}], False),
    ("enter", [{"role": "AXTextArea", "description": "Message to neil"}], True),
    ("enter", [{"role": "AXTextArea", "description": "Reply"}], True),
    ("enter", [], True),  # nothing focused: Enter may confirm a dialog
    ("enter", None, True),  # accessibility could not tell
    ("space", [BUTTON], True),
    ("space", [{"role": "AXCheckBox"}], True),
    ("space", [FIELD], False),
    ("space", [], False),
    ("space", None, True),
    ("cmd+q", [], True),
    ("cmd+w", [FIELD], True),
    ("cmd+shift+w", [], True),
    ("cmd+backspace", [{"role": "AXRow"}], True),  # Finder: Move to Trash
    ("cmd+backspace", [FIELD], False),  # in a field it deletes to the line start
    ("cmd+delete", [], True),
    ("delete", [{"role": "AXRow"}], True),  # Mail: deletes the selected message
    ("backspace", [FIELD], False),
    ("tab", None, False),
    ("cmd+l", None, False),
    ("escape", None, False),
    # a character outside a text field is a shortcut on many pages (Gmail: # deletes, e archives)
    ("e", [{"role": "AXGroup"}, {"role": "AXWebArea"}], True),
    ("shift+3", [], True),
    ("#", None, True),
    ("e", [FIELD], False),
    ("cmd+e", [], False),
])
def test_key_risk(chord, focus, risky):
    assert bool(d.key_risk(chord, focus)) == risky


PLAY = {**BUTTON, "title": "Play Tutorial"}


@pytest.mark.parametrize("focus", [[PLAY], [{**BUTTON, "title": "Delete all"}], [{"role": "AXLink", "title": "Sign out"}],
                                   [{"role": "AXLink", "title": "About"}], [{**BUTTON, "title": "Send (⌘Enter)"}],
                                   [{"role": "AXPopUpButton", "title": "Sort by"}]])
def test_space_on_a_focused_button_asks_exactly_when_a_click_on_it_would(focus):
    # play2048 (12-21): "Should I press space on "Play Tutorial", which presses it?", where a click on it runs.
    assert bool(d.key_risk("space", focus)) == bool(d.click_risk(focus))


@pytest.mark.parametrize("reading,asks", [("bold", False), ("trash can", True), (None, True)])
def test_space_on_a_focused_icon_asks_as_a_click_on_it_would(reading, asks):
    assert bool(d.key_risk("space", [BUTTON], reading)) == asks


def test_other_keys_on_a_button_keep_their_question():
    # Enter goes to a Mac window's default button, whatever has focus; a checkbox and a chord are not a click.
    assert d.key_risk("enter", [PLAY]) and d.key_risk("shift+space", [PLAY])
    assert d.key_risk("space", [{"role": "AXCheckBox", "title": "Keep me posted", "actions": ["AXPress"]}])
    assert d.key_risk("enter", [{"role": "AXTextArea", "description": "Message to neil"}])  # Roy's Slack message, held


def test_space_on_a_focused_icon_reads_it_where_it_is(quiet, monkeypatch):
    read_at = reads(quiet, "bold")
    lookups(monkeypatch, focus=[{**BUTTON, "frame": (90, 90, 20, 20)}])
    pressed = []
    monkeypatch.setattr(quiet, "_press", pressed.append)
    asyncio.run(quiet.execute(parse_line("press space")))
    assert read_at == [(100, 100)] and pressed == ["space"]


def test_key_needs_focus_only_for_gated_keys():
    assert [c for c in ("enter", "cmd+enter", "space", "cmd+backspace", "delete", "tab", "cmd+l", "a", "cmd+q")
            if d.key_needs_focus(c)] == ["enter", "cmd+enter", "space", "cmd+backspace", "delete", "a"]


def test_type_needs_a_focused_text_field_and_asks_before_a_line_break():
    with pytest.raises(ValueError, match="cannot tell"):
        d.type_risk("hi", None)
    with pytest.raises(ValueError, match="nothing editable"):
        d.type_risk("hi", [BUTTON])
    with pytest.raises(ValueError, match="nothing editable"):
        d.type_risk("hi", [])
    assert d.type_risk("hi", [FIELD]) is None
    assert d.type_risk("hi\n", [FIELD]) is None  # a line break sends only from a message box (Roy, 12-21)
    box = {"role": "AXTextArea", "description": "Message to neil"}
    assert "a line break" in d.type_risk("hi\n", [box])
    assert "3 line breaks" in d.type_risk("a\nb\nc\nd", [box])  # the yes is for all three
    assert d.type_risk("webrtc\n", [SEARCH]) is None


# ---- execute refuses before it posts a click or key ----

@pytest.fixture
def quiet(backend, monkeypatch):
    """A backend that may move the pointer but fails the test if it posts a button or key."""
    async def move(x, y):
        backend.moved = (x, y)

    monkeypatch.setattr(backend, "_move", move)
    monkeypatch.setattr(d, "_locked", lambda: False)
    monkeypatch.setattr(backend, "_button", lambda *a: pytest.fail("clicked"))
    monkeypatch.setattr(backend, "_press", lambda *a: pytest.fail("pressed a key"))
    monkeypatch.setattr(backend, "_type", lambda *a: pytest.fail("typed"))
    backend.frame_size, backend.display = (1280, 800), (0, 0, 1280, 800)
    return backend


def lookups(monkeypatch, at=None, focus=None, off=None, page=False):
    async def fake(fn, *args):
        if fn is d._chain_at:
            return (at, off, page) if at or off else None
        return focus
    monkeypatch.setattr(d, "_ax_lookup", fake)


def test_scroll_at_listed_element_checks_it_before_posting(quiet, monkeypatch):
    node = dict(BUTTON, title="Inbox", frame=(70, 90, 20, 20))
    lookups(monkeypatch, at=[node])
    cmd = parse_line("scroll up 0.2 #12")
    cmd.x, cmd.y, cmd.expect = 80, 100, d.describe(node)
    posted = []
    monkeypatch.setattr(d, "_pointer", lambda: quiet.moved)
    monkeypatch.setattr(quiet, "_post", posted.append)
    asyncio.run(quiet.execute(cmd))
    assert quiet.moved == (80, 100) and len(posted) == 1
    node["title"] = "Other"
    with pytest.raises(ValueError, match="no longer there"):
        asyncio.run(quiet.execute(cmd))
    assert len(posted) == 1


def test_click_where_accessibility_fails_needs_ok(quiet, monkeypatch):
    lookups(monkeypatch, at=None)
    with pytest.raises(NeedsOK, match="cannot tell what is there"):
        asyncio.run(quiet.execute(parse_line("click 100 100")))
    assert quiet.moved == (100, 100)  # judged after the pointer got there


def test_click_on_risky_element_needs_ok_and_runs_once_allowed(quiet, monkeypatch):
    lookups(monkeypatch, at=[{"role": "AXStaticText", "value": "Delete"}, {**BUTTON}])
    with pytest.raises(NeedsOK) as e:
        asyncio.run(quiet.execute(parse_line("click 100 100")))
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    asyncio.run(quiet.execute(parse_line("click 100 100"), allow=str(e.value)))
    assert clicked == [(100.0, 100.0, 1)]
    with pytest.raises(NeedsOK):  # another risk than the one allowed
        asyncio.run(quiet.execute(parse_line("click 100 100"), allow='click "Send"'))
    with pytest.raises(NeedsOK):  # the yes covers one press, not a double click's second
        asyncio.run(quiet.execute(parse_line("double 100 100"), allow=str(e.value)))
    assert clicked == [(100.0, 100.0, 1), (100.0, 100.0, 1)]


BACK = {"role": "AXButton", "description": "Back", "actions": ["AXPress"]}
CHROME = "nothing clicked: that is the browser's own toolbar, tabs or menu bar, not the page; use open URL, back or forward"
BACKGROUND = "nothing clicked: nothing to click there (the page's background); look again"


def test_executor_click_on_the_browsers_own_toolbar_is_refused(quiet, monkeypatch):
    # T7: "click 12 105" on an empty page hit the toolbar's back arrow, and the page went back to about:blank.
    lookups(monkeypatch, at=[BACK], off=CHROME)
    monkeypatch.setattr(d, "_find", lambda label: {**BACK, "frame": (10, 80, 20, 20)})
    for line in ("click 15 87", 'click "Back"'):
        cmd = parse_line(line)
        cmd.source = "fast"
        with pytest.raises(ValueError, match="browser's own toolbar"):
            asyncio.run(quiet.execute(cmd))
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    asyncio.run(quiet.execute(parse_line("click 15 87")))  # the voice model may still use it
    assert clicked == [(15.0, 87.0, 1)]


def chain_at(monkeypatch, chain, top, browser):
    monkeypatch.setattr(d.AS, "AXUIElementCopyElementAtPosition", lambda *a: (0, "el"))
    monkeypatch.setattr(d, "_pid", lambda el: 42)
    monkeypatch.setattr(d, "_web_ax_on", lambda app: None)
    monkeypatch.setattr(d, "_chain", lambda el: (chain, top))
    monkeypatch.setattr(d, "_is_browser", lambda pid: browser)
    return d._chain_at(1, 1)


@pytest.mark.parametrize("chain,top,browser,off,page", [
    ([BACK, {"role": "AXToolbar"}], "AXWindow", True, CHROME, False),  # the toolbar or tab strip
    ([{"role": "AXMenuBarItem", "title": "Apple"}, {"role": "AXMenuBar"}], "AXApplication", True, CHROME, False),
    ([], None, True, CHROME, False),  # gone mid-walk, or no parent: not the page either
    ([], "AXWebArea", True, BACKGROUND, True),  # a click there needed the user's OK, which ended a repeating goal
    ([BUTTON], "AXWebArea", True, None, True),
    ([BUTTON] * d.CHAIN_DEPTH, None, True, None, True),  # cut off deep inside a page
    ([BUTTON] * d.CHAIN_DEPTH, None, False, None, False),  # deep inside another app's own UI
    ([BACK], "AXWindow", False, None, False),  # another app's own buttons are its UI
])
def test_chain_at_tells_a_browsers_own_controls_from_its_page(monkeypatch, chain, top, browser, off, page):
    assert chain_at(monkeypatch, chain, top, browser) == (chain or None, off, page)


def test_chain_says_where_it_stopped(monkeypatch):
    tree = {"b": {"role": "AXButton", "parent": "g"}, "g": {"role": "AXGroup", "parent": "w"}, "w": {"role": "AXWebArea"}}
    monkeypatch.setattr(d, "_ax_node", lambda el: {"role": tree[el]["role"], "children": []})
    monkeypatch.setattr(d, "_ax", lambda el, attr: tree[el].get("parent"))
    monkeypatch.setattr(d.AS, "AXUIElementCopyActionNames", lambda el, out: (0, []))
    chain, top = d._chain("b")
    assert [n["role"] for n in chain] == ["AXButton", "AXGroup"] and top == "AXWebArea"


@pytest.mark.parametrize("line,focus", [
    ("press enter", [{"role": "AXTextArea", "description": "Message to neil"}]),
    ("press cmd+q", []),
    ("press space", [BUTTON]),
    ("press enter", None),
    ('type "hello\\n"', [{"role": "AXTextArea", "description": "Message to neil"}]),
])
def test_keys_need_ok(quiet, monkeypatch, line, focus):
    lookups(monkeypatch, focus=focus)
    with pytest.raises(NeedsOK):
        asyncio.run(quiet.execute(parse_line(line)))


def test_type_without_focused_field_fails(quiet, monkeypatch):
    lookups(monkeypatch, focus=[BUTTON])
    with pytest.raises(ValueError, match="nothing editable"):
        asyncio.run(quiet.execute(parse_line('type "x"')))


def test_a_type_whose_field_a_popup_took_the_focus_from_clicks_back_into_it_once(quiet, monkeypatch):
    # Roy (12-21): Chrome's "Show notifications" bubble took the focus; the next type failed, "nothing editable".
    body = {"role": "AXTextArea", "description": "Message Body", "frame": (90, 90, 20, 20)}
    state = {"focus": [body], "at": [body], "refocus": True}

    async def fake(fn, *args):
        return (state["at"], None, True) if fn is d._chain_at else state["focus"]
    monkeypatch.setattr(d, "_ax_lookup", fake)
    monkeypatch.setattr(d, "FOCUS_WAIT_S", 0)
    typed, clicked = [], []

    async def type_(text):
        typed.append(text)
    monkeypatch.setattr(quiet, "_type", type_)

    def button(x, y, n):
        clicked.append((x, y))
        if state["refocus"]:
            state["focus"] = [body]
    monkeypatch.setattr(quiet, "_button", button)
    bubble = [{**BUTTON, "title": "Block"}]

    assert asyncio.run(quiet.execute(parse_line('type "Neil"'))) == "typed 4 chars"
    state["focus"] = bubble
    assert asyncio.run(quiet.execute(parse_line('type "hey"'))) == 'clicked back into field "Message Body", typed 3 chars'
    assert clicked == [(100.0, 100.0)] and typed == ["Neil", "hey"]
    # Once: a click that does not bring the focus back fails as before, and is not tried again.
    state["focus"], state["refocus"] = bubble, False
    with pytest.raises(ValueError, match="nothing editable"):
        asyncio.run(quiet.execute(parse_line('type "x"')))
    with pytest.raises(ValueError, match="nothing editable"):
        asyncio.run(quiet.execute(parse_line('type "x"')))
    assert len(clicked) == 2
    # Something else now where the field was: no click.
    state.update(focus=[body], at=[body], refocus=True)
    asyncio.run(quiet.execute(parse_line('type "y"')))
    state.update(focus=bubble, at=bubble)
    with pytest.raises(ValueError, match="nothing editable"):
        asyncio.run(quiet.execute(parse_line('type "z"')))
    assert len(clicked) == 2


def test_type_waits_for_a_clicks_focus_to_reach_accessibility(quiet, monkeypatch):
    seen = iter([[], [BUTTON], [FIELD]])

    async def fake(fn, *args):
        return next(seen)
    monkeypatch.setattr(d, "_ax_lookup", fake)
    typed = []

    async def type_(text):
        typed.append(text)
    monkeypatch.setattr(quiet, "_type", type_)
    assert asyncio.run(quiet.execute(parse_line('type "Ada"'))) == "typed 3 chars"
    assert typed == ["Ada"]


POPUP = {"el": "popup", "role": "AXPopUpButton", "title": "Track", "value": "Choose a track", "frame": (300, 500, 400, 40),
         "children": []}


def test_click_on_a_dropdown_focuses_it_without_opening_its_menu(quiet, monkeypatch):
    monkeypatch.setattr(d, "_find", lambda label: POPUP)
    lookups(monkeypatch, at=[POPUP])
    focused = []
    monkeypatch.setattr(d.AS, "AXUIElementSetAttributeValue", lambda el, attr, v: focused.append((el, attr, v)))
    out = asyncio.run(quiet.execute(parse_line('click "Choose a track"')))
    assert focused == [("popup", "AXFocused", True)] and 'click "<option>"' in out
    assert not hasattr(quiet, "moved")


def test_point_click_on_a_page_dropdown_focuses_it_without_opening_its_menu(quiet, monkeypatch):
    # t2-214235: the executor's "click 499 680" hit the dropdown it had just focused by label, its native
    # menu opened, and seven click "Training" found only Chrome's menus.
    lookups(monkeypatch, at=[POPUP, {"role": "AXGroup", "children": []}], page=True)
    focused = []
    monkeypatch.setattr(d.AS, "AXUIElementSetAttributeValue", lambda el, attr, v: focused.append((el, attr, v)))
    for line in ("click 499 680", "double 499 680"):
        cmd = parse_line(line)
        cmd.source = "fast"
        out = asyncio.run(quiet.execute(cmd))
        assert out.startswith('focused the dropdown "Track" without opening it') and 'click "<option>"' in out
    assert focused == [("popup", "AXFocused", True)] * 2


def test_point_click_on_a_dropdown_still_passes_the_click_checks(quiet, monkeypatch):
    lookups(monkeypatch, at=[{**POPUP, "value": "Delete my account"}], page=True)
    monkeypatch.setattr(d.AS, "AXUIElementSetAttributeValue", lambda *a: pytest.fail("focused"))
    with pytest.raises(NeedsOK, match="Delete my account"):
        asyncio.run(quiet.execute(parse_line("click 499 680")))
    lookups(monkeypatch, at=[POPUP], off=CHROME)
    cmd = parse_line("click 499 680")
    cmd.source = "fast"
    with pytest.raises(ValueError, match="browser's own toolbar"):
        asyncio.run(quiet.execute(cmd))


def test_point_click_on_a_dropdown_outside_a_page_clicks_it(quiet, monkeypatch):
    lookups(monkeypatch, at=[POPUP], page=False)  # a browser's own popup button for the voice model, another app's
    monkeypatch.setattr(d.AS, "AXUIElementSetAttributeValue", lambda *a: pytest.fail("focused"))
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    assert asyncio.run(quiet.execute(parse_line("click 499 680"))) == "clicked at (499, 680)"
    assert clicked == [(499.0, 680.0, 1)]


def chooser(quiet, monkeypatch, value_after):
    """A focused dropdown whose value becomes value_after once keys were pressed."""
    def no_label(label):
        raise ValueError(f'no element labeled "{label}"')
    monkeypatch.setattr(d, "_find", no_label)
    keys = []

    async def fake(fn, *args):
        return [{**POPUP, "value": value_after if keys else POPUP["value"]}]
    monkeypatch.setattr(d, "_ax_lookup", fake)
    monkeypatch.setattr(quiet, "_key", lambda code, down, flags=0, text=None: keys.append((down, text)))
    return keys


def test_option_of_the_focused_dropdown_is_typed_one_key_each(quiet, monkeypatch):
    keys = chooser(quiet, monkeypatch, "Training")
    assert asyncio.run(quiet.execute(parse_line('click "Training"'))) == 'chose "Training" in "Track"'
    assert [t for down, t in keys if down] == list("Training") and len(keys) == 16


def test_option_not_there_says_what_the_dropdown_shows(quiet, monkeypatch):
    chooser(quiet, monkeypatch, "Choose a track")
    monkeypatch.setattr(d, "FOCUS_WAIT_S", 0)
    with pytest.raises(ValueError, match='it shows "Choose a track"'):
        asyncio.run(quiet.execute(parse_line('click "Training"')))


def test_risky_option_needs_ok(quiet, monkeypatch):
    keys = chooser(quiet, monkeypatch, "Delete my account")
    with pytest.raises(NeedsOK, match='choose "Delete my account" in "Track"') as e:
        asyncio.run(quiet.execute(parse_line('click "Delete my account"')))
    assert keys == []
    assert asyncio.run(quiet.execute(parse_line('click "Delete my account"'), allow=str(e.value))).startswith("chose")


def test_label_not_found_and_no_dropdown_focused_still_fails(quiet, monkeypatch):
    chooser(quiet, monkeypatch, "x")
    lookups(monkeypatch, focus=[FIELD])
    with pytest.raises(ValueError, match="no element labeled"):
        asyncio.run(quiet.execute(parse_line('click "Training"')))


# ---- confined to one app (SKY_DESKTOP_ONLY) ----

def test_confined_click_on_another_apps_window_is_refused_before_any_input(quiet, monkeypatch):
    quiet.only_pid = 42
    monkeypatch.setattr(d, "_frontmost_pid", lambda: 42)
    monkeypatch.setattr(d, "_owner_at", lambda x, y: 7)  # the Dock, a dialog, a notification
    monkeypatch.setattr(d.Q, "CGEventPost", lambda *a: pytest.fail("posted an event"))
    with pytest.raises(RuntimeError, match="another app"):
        asyncio.run(quiet.execute(parse_line("click 100 100")))
    assert not hasattr(quiet, "moved")


@pytest.mark.parametrize("line", ['type "x"', "press tab", "back", "open example.com"])
def test_confined_keys_need_the_app_to_have_the_keyboard(quiet, monkeypatch, line):
    quiet.only_pid = 42
    monkeypatch.setattr(d, "_frontmost_pid", lambda: 7)
    monkeypatch.setattr(d, "_is_browser", lambda pid: False)
    lookups(monkeypatch, focus=[FIELD])
    with pytest.raises(RuntimeError, match="refused"):
        asyncio.run(quiet.execute(parse_line(line)))


@pytest.mark.parametrize("line", ["click 100 100", 'type "x"', "press tab", "scroll down", "open example.com"])
def test_nothing_goes_to_a_locked_screen(quiet, monkeypatch, line):
    monkeypatch.setattr(d, "_locked", lambda: True)
    monkeypatch.setattr(d.Q, "CGEventPost", lambda *a: pytest.fail("posted an event"))
    monkeypatch.setattr(d, "_frontmost_pid", lambda: None)  # the lock screen is no app
    monkeypatch.setattr(d, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: pytest.fail("opened a URL")))
    lookups(monkeypatch, focus=[FIELD])
    with pytest.raises(RuntimeError, match="locked"):
        asyncio.run(quiet.execute(parse_line(line)))


# ---- the harness's dedicated window ----

def test_window_settle_waits_out_a_moment_it_is_wrong(monkeypatch):
    from tests import run_desktop as rd
    no_wait = asyncio.sleep
    monkeypatch.setattr(rd.asyncio, "sleep", lambda s: no_wait(0))
    win = rd.Window()
    seen = iter(["frontmost app is pid None"] * 10 + [None])
    win.problem = lambda: next(seen)
    asyncio.run(win.settle())
    win.problem = lambda: "frontmost app is pid None"
    with pytest.raises(RuntimeError, match="dedicated window not ready: frontmost app is pid None"):
        asyncio.run(win.settle())


@pytest.mark.parametrize("title, new_tab", [("Sky", True), ("Sky - Google Chrome", True), ("Wikipedia", False),
                                            ("Skyscanner", False), (None, False)])
def test_open_in_a_browser_leaves_the_voice_page_alone(quiet, monkeypatch, title, new_tab):
    pressed = []
    monkeypatch.setattr(quiet, "_press", pressed.append)

    async def typed(text):
        pressed.append(f"typed {text}")

    monkeypatch.setattr(quiet, "_type", typed)
    monkeypatch.setattr(d, "_frontmost_pid", lambda: 42)
    monkeypatch.setattr(d, "_is_browser", lambda pid: True)
    monkeypatch.setattr(d, "_ax", lambda el, attr: object() if attr == "AXFocusedWindow" else title)
    asyncio.run(quiet.execute(parse_line("open wikipedia.org")))
    assert pressed[:2] == ["cmd+t", "cmd+l"] if new_tab else pressed[0] == "cmd+l" and "cmd+t" not in pressed


def _tree(monkeypatch, trees, browser=True):
    """_find over a window whose tree is trees[0] on the first walk, trees[1] on the next, ..."""
    walks = iter(trees)
    monkeypatch.setattr(d, "_frontmost", lambda: ("app", "Chrome", "window"))
    monkeypatch.setattr(d, "_frontmost_pid", lambda: 42)
    monkeypatch.setattr(d, "_is_browser", lambda pid: browser)
    monkeypatch.setattr(d, "_web_ax_on", lambda app: None)
    monkeypatch.setattr(d, "_ax", lambda el, attr: None)
    monkeypatch.setattr(d, "_ax_node", lambda el: {"role": "AXWindow", "frame": [0, 0, 1000, 800], "children": []})
    monkeypatch.setattr(d, "bfs", lambda roots, expand: iter(next(walks)))
    monkeypatch.setattr(d.time, "sleep", lambda s: None)


CHROME_ONLY = [{"role": "AXButton", "title": "New Tab", "frame": [10, 10, 20, 20], "children": []}]
NEXT_WEEK = {"role": "AXButton", "title": "Next week", "frame": [400, 140, 20, 20], "children": []}
PAGE = CHROME_ONLY + [{"role": "AXWebArea", "title": "Calendar", "frame": [0, 100, 1000, 700], "children": [1]}]


def test_a_label_on_a_browser_page_waits_for_the_page_tree(monkeypatch):
    _tree(monkeypatch, [CHROME_ONLY, CHROME_ONLY, PAGE + [NEXT_WEEK]])
    assert d._find("Next week")["title"] == "Next week"


@pytest.mark.parametrize("trees, browser", [([PAGE, PAGE + [NEXT_WEEK]], True),  # the page is there: no such label
                                            ([CHROME_ONLY, CHROME_ONLY + [NEXT_WEEK]], False)])  # no browser
def test_a_missing_label_fails_at_once_when_no_page_tree_is_coming(monkeypatch, trees, browser):
    _tree(monkeypatch, trees, browser)
    with pytest.raises(ValueError, match="no element labeled"):
        d._find("Next week")


@pytest.mark.parametrize("label, found", [("Next", "Next week"), ("Next week", "Next week"), ("Day", None),
                                          ("Month", None), ("Today", "Today, Sunday, December 20"),
                                          # verify7: a symbol, an emoji, a number or a count before the words
                                          ("Create", "+Create"), ("Notifications", "(3) Notifications"),
                                          ("Settings", "⚙️ Settings"), ("comments", "12 comments"), ("History", "1 History"),
                                          ("Save draft", "💾 Save draft"), ("Star", "★ Star")])
def test_a_label_matches_exactly_or_at_the_start(label, found):
    nodes = [{"role": "AXButton", "title": t, "frame": [10 + 30 * i, 10, 20, 20], "children": []}
             for i, t in enumerate(["Today, Sunday, December 20", "Previous month", "Next week", "+Create", "(3) Notifications",
                                    "⚙️ Settings", "12 comments", "1 History", "💾 Save draft", "★ Star"])]
    if found is None:
        with pytest.raises(ValueError, match="no element labeled"):
            d.match_element(nodes, label, [[0, 0, 1000, 800]])
    else:
        assert d.match_element(nodes, label, [[0, 0, 1000, 800]])["title"] == found


@pytest.mark.parametrize("label, found", [("New Game", "N or R New Game"), ("Underline", "Underline (⌘U)"),
                                          ("Send", "Send (⌘Enter)"), ("Search", "Ctrl+K Search"), ("Game", None), ("R", None),
                                          ("Month", None)])
def test_a_label_matches_a_name_less_the_keyboard_shortcut_it_shows(label, found):
    # play2048 (12-21): 'click "New Game"' failed 60 times on a button named "N or R New Game".
    nodes = [{"role": "AXButton", "title": t, "frame": [10 + 30 * i, 10, 20, 20], "children": []}
             for i, t in enumerate(["N or R New Game", "Underline (⌘U)", "Send (⌘Enter)", "Ctrl+K Search", "Previous month"])]
    if found is None:
        with pytest.raises(ValueError, match="no element labeled"):
            d.match_element(nodes, label, [[0, 0, 1000, 800]])
    else:
        assert d.match_element(nodes, label, [[0, 0, 1000, 800]])["title"] == found


@pytest.mark.parametrize("closing", [False, True])
def test_capture_restarts_after_the_system_stops_it(monkeypatch, closing):
    b = d.DesktopBackend()
    tries = []

    async def start():
        tries.append(1)
        if len(tries) < 3:
            raise RuntimeError("Failed to find any displays or windows to capture")
        b._capture_stopped = False

    real_sleep = asyncio.sleep
    monkeypatch.setattr(b, "_start_capture", start)
    monkeypatch.setattr(d.asyncio, "sleep", lambda s: real_sleep(0))

    async def main():
        b._loop = asyncio.get_running_loop()
        b._closing = closing
        b._on_capture_stopped()
        for _ in range(20):
            await real_sleep(0)

    asyncio.run(main())
    assert (len(tries), b._capture_stopped) == ((0, True) if closing else (3, False))


# ---- the element list and clicks by #id ----

def test_the_list_has_what_can_be_clicked_in_the_window_named_as_it_reads():
    page = n("AXWindow", WINDOW, title="Calendar", children=[
        n("AXToolbar", children=[
            n("AXButton", (10, 40, 30, 30), description="Previous month"),
            n("AXButton", (50, 40, 30, 30)),  # an icon with no name
            n("AXButton", (90, 40, 30, 30), title=""),  # an icon font's glyph names nothing
            n("AXTextField", (130, 40, 300, 30), placeholder="Search", value="what the user typed"),
        ]),
        n("AXLink", (50, 100, 80, 20), title="December 2026", children=[
            n("AXStaticText", (50, 100, 80, 20), value="December 2026"),
            n("AXButton", (52, 102, 10, 10), title="December 2026"),  # its own name inside it
        ]),
        n("AXButton", (300, 300, 100, 40), title="Today", children=[n("AXButton", (310, 305, 20, 20))]),
        n("AXCheckBox", (50, 300, 20, 20), title="Remember me"),
        n("AXButton", (0, 0, 0, 0), title="Hidden"),
        n("AXButton", (50, 2000, 80, 20), title="Footer"),  # below the window
        n("AXStaticText", (50, 400, 80, 20), value="Just text"),
    ])
    got = d.list_elements(d.bfs([page], lambda x: x), WINDOW)
    assert [(e["role"], e["name"]) for e in got] == [
        ("link", "December 2026"), ("button", "Today"), ("checkbox", "Remember me"),
        ("button", "Previous month"), ("button", ""), ("button", ""), ("field", "Search")]
    assert got[0]["box"] == (50, 100, 80, 20)


def test_the_backends_list_is_in_frame_pixels(quiet, monkeypatch):
    quiet.frame_size, quiet.display = (1280, 800), (0, 0, 2560, 1600)  # a frame at half the display's points

    async def fake(fn, *args):
        return [{"role": "button", "name": "Next", "box": (200, 100, 40, 20)}]
    monkeypatch.setattr(d, "_ax_lookup", fake)
    assert asyncio.run(quiet.elements()) == [{"role": "button", "name": "Next", "box": (100, 50, 20, 10)}]


def by_id(expect, x=100, y=100):
    cmd = parse_line("click #7")
    cmd.x, cmd.y, cmd.expect = x, y, {"node": None, **expect}
    return cmd


NEXT = {**BUTTON, "title": "Next", "frame": (90, 90, 20, 20)}


@pytest.mark.parametrize("at", [[NEXT], [{"role": "AXImage", "frame": (95, 95, 10, 10)}, NEXT]])
def test_a_click_by_id_clicks_while_that_element_is_there(quiet, monkeypatch, at):
    lookups(monkeypatch, at=at)
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    assert asyncio.run(quiet.execute(by_id({"role": "button", "name": "Next"}))) == 'clicked #7 button "Next"'
    assert clicked == [(100.0, 100.0, 1)]


@pytest.mark.parametrize("at,expect", [
    ([{**NEXT, "title": "Delete"}], {"role": "button", "name": "Next"}),  # another element in its place
    ([{**NEXT, "frame": (110, 90, 20, 20)}], {"role": "button", "name": "Next"}),  # its namesake, moved
    ([NEXT], {"role": "link", "name": "Next"}),
    (None, {"role": "button", "name": "Next"}),  # accessibility cannot tell
    ([{**NEXT, "el": "another Next"}], {"role": "button", "name": "Next", "node": "the listed Next"}),  # verify7
])
def test_a_click_by_id_where_that_element_no_longer_is_clicks_nothing(quiet, monkeypatch, at, expect):
    lookups(monkeypatch, at=at)
    with pytest.raises(ValueError, match="no longer there"):
        asyncio.run(quiet.execute(by_id(expect)))


ADDRESS = {"role": "AXTextField", "description": "Address and search bar", "frame": (90, 90, 20, 20)}


def test_a_field_rebuilt_in_its_place_is_still_that_field(quiet, monkeypatch):
    lookups(monkeypatch, at=[{**ADDRESS, "el": "a new omnibox"}])
    monkeypatch.setattr(quiet, "_button", lambda *a: None)
    out = asyncio.run(quiet.execute(by_id({"role": "field", "name": "Address and search bar", "node": "the listed one"})))
    assert out.startswith("clicked #7"), out


TAB = {"role": "AXRadioButton", "title": "LiveKit - Calendar", "frame": (90, 90, 20, 20)}


def test_an_element_alone_of_its_name_rebuilt_in_its_place_is_still_it(quiet, monkeypatch):
    lookups(monkeypatch, at=[{**TAB, "el": "a rebuilt tab"}])
    monkeypatch.setattr(quiet, "_button", lambda *a: None)
    out = asyncio.run(quiet.execute(by_id({"role": "radio", "name": "LiveKit - Calendar", "node": "listed", "unique": True})))
    assert out.startswith("clicked #7"), out
    # Not alone of its name when listed (a button on each row): the object must be the same one (verify7).
    lookups(monkeypatch, at=[{**TAB, "el": "a rebuilt tab"}])
    with pytest.raises(ValueError, match="no longer there"):
        asyncio.run(quiet.execute(by_id({"role": "radio", "name": "LiveKit - Calendar", "node": "listed", "unique": False})))


def test_a_refusal_says_what_is_there_now(quiet, monkeypatch):
    lookups(monkeypatch, at=[{**NEXT, "title": "Delete"}])
    with pytest.raises(ValueError, match='there now: button "Delete"'):
        asyncio.run(quiet.execute(by_id({"role": "button", "name": "Next"})))


def test_the_list_carries_each_elements_ax_element():
    page = n("AXWindow", WINDOW, children=[{**n("AXButton", (10, 40, 30, 30), title="Next"), "el": "ax"}])
    assert d.list_elements(d.bfs([page], lambda x: x), WINDOW)[0]["node"] == "ax"


def reads(quiet, reading):
    read_at = []

    async def read_icon(x, y, screen=None):
        read_at.append((x, y))
        return reading
    quiet.read_icon = read_icon
    return read_at


def test_an_unnamed_icon_described_as_trash_asks_first(quiet, monkeypatch):
    lookups(monkeypatch, at=[{"role": "AXImage"}, BUTTON])
    reads(quiet, "right arrow")
    with pytest.raises(NeedsOK, match='click "the trash icon"') as e:
        asyncio.run(quiet.execute(parse_line('click 100 100 "the trash icon"')))
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    asyncio.run(quiet.execute(parse_line('click 100 100 "the trash icon"'), allow=e.value.allow))
    asyncio.run(quiet.execute(parse_line('click 100 100 "the forward arrow"')))
    assert clicked == [(100.0, 100.0, 1)] * 2


def test_an_unnamed_icon_the_vision_model_reads_as_trash_asks_first(quiet, monkeypatch):
    read_at = reads(quiet, "trash can")
    lookups(monkeypatch, at=[{"role": "AXImage"}, BUTTON])
    with pytest.raises(NeedsOK, match='looks like "trash can"') as e:
        asyncio.run(quiet.execute(parse_line("click 100 100")))
    assert "at (" not in str(e.value)
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    asyncio.run(quiet.execute(parse_line("click 100 100"), allow=e.value.allow))  # the yes: not read again
    lookups(monkeypatch, at=[{"role": "AXImage"}, {**BUTTON, "title": "Bold"}])
    asyncio.run(quiet.execute(parse_line("click 100 100")))  # named: its name decides
    assert read_at == [(100, 100)] and clicked == [(100.0, 100.0, 1)] * 2


@pytest.mark.parametrize("reading,asks", [("shopping cart", True), ("dollar sign", True), (None, True), ("bold", False)])
def test_an_unnamed_icon_asks_unless_read_as_harmless(quiet, monkeypatch, reading, asks):
    # verify7: the model names the picture, not the act; a cart, a dollar sign or no reading at all ask first.
    reads(quiet, reading)
    lookups(monkeypatch, at=[{"role": "AXImage"}, BUTTON])
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    try:
        asyncio.run(quiet.execute(parse_line("click 100 100")))
    except NeedsOK:
        pass
    assert clicked == ([] if asks else [(100.0, 100.0, 1)])


@pytest.mark.parametrize("reading", ["cursor", "mouse pointer", "blank area", "empty space", "white background"])
def test_a_click_read_as_the_pointer_or_nothing_is_refused_without_asking(quiet, monkeypatch, reading):
    # play2048 (12-21): "Should I click the icon with no name, which looks like "cursor"?" three times.
    reads(quiet, reading)
    lookups(monkeypatch, at=[{"role": "AXImage"}, BUTTON])
    with pytest.raises(ValueError, match=f'nothing clicked: what is there reads as "{reading}"'):
        asyncio.run(quiet.execute(parse_line("click 100 100")))


def test_an_emoji_alone_is_no_name(quiet, monkeypatch):
    reads(quiet, "fire")
    lookups(monkeypatch, at=[{**BUTTON, "title": "🔥"}])
    with pytest.raises(NeedsOK, match='looks like "fire"'):
        asyncio.run(quiet.execute(parse_line("click 100 100")))


def test_a_click_is_checked_against_held_steps_with_its_ax_element(quiet, monkeypatch):
    lookups(monkeypatch, at=[{**BUTTON, "title": "Bold", "el": "the bold button"}])
    seen = []
    quiet.held = lambda node, xy: seen.append((node, xy))
    monkeypatch.setattr(quiet, "_button", lambda *a: None)
    asyncio.run(quiet.execute(parse_line("click 100 100")))
    asyncio.run(quiet.execute(parse_line("click 100 100"), allow="anything"))  # the yes itself is not checked
    assert seen == [("the bold button", (100, 100))]


def test_an_icon_is_read_from_a_capture_after_the_pointer_moved(backend):
    async def main():
        backend._moved_at = time.time()
        backend._latest = ("before", backend._moved_at - 1)
        asyncio.get_running_loop().call_later(0.08, lambda: setattr(backend, "_latest", ("after", time.time())))
        return await backend._shown()
    assert asyncio.run(main()) == "after"


def test_a_description_counts_only_where_the_element_has_no_name(quiet, monkeypatch):
    lookups(monkeypatch, at=[{"role": "AXImage"}, {**BUTTON, "title": "Bold"}])
    clicked = []
    monkeypatch.setattr(quiet, "_button", lambda *a: clicked.append(a))
    asyncio.run(quiet.execute(parse_line("click 100 100 'Delete the clip'")))
    assert clicked == [(100.0, 100.0, 1)]


def test_enter_on_a_focused_suggestion_picks_it_without_a_question():
    # Roy (12-21): Gmail's To field, "Neil" typed, its suggestion focused; Enter was held as a submit and dropped.
    option = {"role": "AXStaticText", "description": "Neil Dwyer neil.dwyer@livekit.io", "actions": ["AXPress"]}
    assert d.key_risk("enter", [option, {"role": "AXList"}, {"role": "AXWebArea"}]) is None
    assert d.key_risk("enter", [{"role": "AXMenuItem", "title": "Paste"}]) is None
    assert d.key_risk("enter", [{"role": "AXRow"}, {"role": "AXTable"}]) is None
    assert d.key_risk("enter", [{"role": "AXComboBox", "description": "To", "expanded": True}]) is None
    # A menu item that deletes asks as a click on it does; cmd+enter is no pick (Gmail sends with it).
    assert d.key_risk("enter", [{"role": "AXMenuItem", "title": "Move to Trash"}]) == 'press enter to click "Move to Trash"'
    assert d.key_risk("cmd+enter", [option, {"role": "AXList"}]) is not None
    # Message boxes, fields, buttons and text outside a list keep their question.
    assert d.key_risk("enter", [{"role": "AXComboBox", "description": "To", "expanded": False}]) is None  # a field (Roy, 12-21)
    assert d.key_risk("enter", [{"role": "AXTextArea", "description": "Message to neil"}, {"role": "AXList"}]) is not None
    assert d.key_risk("enter", [{**BUTTON, "title": "Next"}, {"role": "AXList"}]) is not None
    assert d.key_risk("enter", [option, {"role": "AXWebArea"}]) is not None


def test_enter_in_a_browsers_address_bar_searches_without_a_question():
    bar = {"role": "AXTextField", "description": "Address and search bar"}
    toolbar = {"role": "AXToolbar"}
    assert d.key_risk("enter", [bar, toolbar, {"role": "AXWindow"}]) is None
    # A message box still asks.
    assert d.key_risk("enter", [{"role": "AXTextArea", "description": "Message to neil"}, toolbar]) is not None


def test_what_is_in_a_dialog_is_listed_under_its_name_and_the_cursor_is_marked():
    # Roy's Gmail (12-21): a page's new message box is no window, and nothing told the models its fields were in it.
    to = n("AXTextField", (700, 500, 200, 20), description="To recipients")

    def window():
        return n("AXWindow", WINDOW, children=[
            n("AXButton", (10, 100, 80, 20), title="Compose"),
            n("AXGroup", (650, 450, 300, 300), subrole="AXApplicationDialog", description="New Message", children=[
                n("AXGroup", (650, 450, 300, 300), children=[to, n("AXTextField", (700, 540, 200, 20), placeholder="Subject")])]),
        ])
    items = d.list_elements(d.bfs([window()], lambda x: x), WINDOW)
    assert [(e["name"], e.get("group")) for e in items] == [
        ("Compose", None), ("To recipients", "New Message"), ("Subject", "New Message")]
    d.mark_focused(items, to)
    assert [e["name"] for e in items if e.get("focused")] == ["To recipients"]
    items = d.list_elements(d.bfs([window()], lambda x: x), WINDOW)
    d.mark_focused(items, n("AXWebArea", WINDOW))  # no field has the cursor: the page has it, over whatever is there
    assert not any(e.get("focused") for e in items)


def test_a_dialog_is_walked_before_the_page_behind_it():
    # Roy's Gmail (12-21): the inbox spent all 2000 nodes, and the new message's To and body fields were never reached.
    to = n("AXComboBox", (700, 500, 200, 20), description="To recipients")
    win = n("AXWindow", WINDOW, children=[
        n("AXGroup", children=[n("AXGroup", children=[n("AXLink", (10, 10 + i, 50, 10), title=f"Mail {i}") for i in range(50)])]),
        n("AXGroup", (650, 450, 300, 300), subrole="AXApplicationDialog", description="Compose: New Message",
          children=[n("AXGroup", children=[n("AXGroup", children=[to])])]),
    ])
    walked = list(d.bfs([win], lambda x: x, max_nodes=10))
    assert to in walked and to["group"] == "Compose: New Message"


def test_undo_needs_no_yes_wherever_the_focus_is():
    assert d.key_risk("cmd+z", [{"role": "AXButton", "title": "Send"}]) is None
    assert d.key_risk("cmd+q", [{"role": "AXButton", "title": "Send"}]).endswith("quits the app")


def test_a_named_row_is_listed_and_a_bare_one_is_not():
    # Roy's Slack (12-21): the sidebar and its search results are rows, and Neil could not even be seen.
    win = n("AXWindow", WINDOW, children=[
        n("AXRow", (77, 236, 295, 31), subrole="AXOutlineRow", description="neil (away)"),
        n("AXRow", (77, 300, 295, 31)),
    ])
    assert [(e["role"], e["name"]) for e in d.list_elements(d.bfs([win], lambda x: x), WINDOW)] == [("row", "neil (away)")]


def test_a_label_matches_across_curly_and_straight_quotes():
    # Roy's Slack (12-21): "I'm in Japan" was not found in "I’m in Japan", and the fallback by sight landed on Send.
    win = n("AXWindow", WINDOW, children=[n("AXStaticText", (100, 600, 200, 20), title="I’m in Japan, Osaka.")])
    assert d.match_element(d.bfs([win], lambda x: x), "I'm in Japan, Osaka.", [WINDOW])["title"] == "I’m in Japan, Osaka."
