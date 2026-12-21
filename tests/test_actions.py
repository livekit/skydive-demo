"""The actions OpenAI's Skydive scenes need: drag, launch, keys, confinement to several apps, the desktop element list
of non-browser apps and the text brain's description of the Mac. Nothing here posts an event to the Mac, launches an
app or reads accessibility: the desktop's glue is stood in for, and the browser is a headless Chromium."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
import Quartz as Q

from sky import desktop as d
from sky import text_brain
from sky.backend import NeedsOK, canvas_risk, drag_risk, icon_risk
from sky.browser import BAR, H, W
from sky.browser import CANVAS as CANVAS_ASK
from sky.protocol import parse_line
from tests.test_safety import FIRE, Harness

# ---- the lines ----


@pytest.mark.parametrize("line, want", [
    ("drag 100 200 300 400", dict(x=100, y=200, x2=300, y2=400, ref=None)),
    ("drag 10.5 20 30 40.5", dict(x=10.5, y=20, x2=30, y2=40.5)),
    ("drag #12 600 700", dict(ref=12, x=None, x2=600, y2=700)),
    ('launch "QuickTime Player"', dict(target="QuickTime Player")),
    ("launch Finder", dict(target="Finder")),
])
def test_drag_and_launch_lines(line, want):
    c = parse_line(line)
    assert {k: getattr(c, k) for k in want} == want


@pytest.mark.parametrize("line", ["drag", "drag 1 2 3", "drag #3 4", "drag a b c d", "drag #x 1 2", "launch"])
def test_bad_drag_and_launch_lines(line):
    with pytest.raises(ValueError):
        parse_line(line)


CMD, CTRL = Q.kCGEventFlagMaskCommand, Q.kCGEventFlagMaskControl


@pytest.mark.parametrize("chord, want", [("left", ([], 123, 0)), ("right", ([], 124, 0)), ("up", ([], 126, 0)),
                                         ("down", ([], 125, 0)), ("ArrowLeft", ([], 123, 0)), ("cmd+w", ([55], 13, CMD)),
                                         ("cmd+n", ([55], 45, CMD)), ("space", ([], 49, 0)),
                                         ("cmd+ctrl+f", ([55, 59], 3, CMD | CTRL))])
def test_the_scenes_keys(chord, want):
    assert d.parse_chord(chord) == want


def test_arrows_are_never_asked_about_and_cmd_w_is():
    """2048 by voice: an arrow outside a text field runs (S1); closing a window asks, as before."""
    assert all(d.key_risk(k, []) is None for k in ("left", "right", "up", "down"))
    assert "closes the window" in d.key_risk("cmd+w", [])


# ---- what a drag asks ----

def test_drag_questions_read_as_a_drag():
    assert drag_risk('"Budget.pdf"', None, "click the Trash") == 'drag "Budget.pdf" onto the Trash'
    assert drag_risk("", None, 'click "Delete"') == 'drag onto "Delete"'
    assert drag_risk("", 'click "Delete"', None) == 'drag from "Delete"'
    assert drag_risk("", 'click "Send"', 'click "Trash"') == 'drag from "Send" onto "Trash"'
    canvas = "click on a picture the page draws (a canvas), which this computer cannot read"
    assert drag_risk("", canvas, canvas) == "drag on a picture the page draws (a canvas), which this computer cannot read"
    assert drag_risk('"x"', None, None) is None


TRASH = {"role": "AXDockItem", "subrole": "AXTrashDockItem", "title": "Bin", "actions": ["AXPress"]}  # en-GB's name
DOCK = {"role": "AXList", "description": "Dock"}


@pytest.mark.parametrize("chain, risky", [
    ([TRASH, DOCK], True),  # whatever its name
    ([{"role": "AXDockItem", "subrole": "AXFolderDockItem", "title": "Downloads", "actions": ["AXPress"]}, DOCK], False),
    ([{"role": "AXStaticText", "value": "Delete"}, {"role": "AXButton", "actions": ["AXPress"]}], True),
    ([{"role": "AXImage", "title": "Videos"}, {"role": "AXGroup"}], False),  # a folder
    ([{"role": "AXTextArea", "description": "Delete reason"}], False),  # text dropped into a field
])
def test_drop_risk(chain, risky):
    assert bool(d.drop_risk(chain)) == risky


# ---- the desktop's drag ----

class FakeLoop:
    def call_soon_threadsafe(self, fn, *args):
        pass


def backend(monkeypatch):
    """A desktop backend on a 1280x800 display whose frames are 1280x800, that posts nothing."""
    b = d.DesktopBackend()
    b._loop = FakeLoop()
    b.frame_size, b.display = (1280, 800), (0, 0, 1280, 800)
    monkeypatch.setattr(d, "_locked", lambda: False)
    monkeypatch.setattr(d.Q, "CGEventPost", lambda *a: pytest.fail("posted an event"))

    async def move(x, y):
        b.moved = (x, y)
    monkeypatch.setattr(b, "_move", move)
    b.dragged = []

    async def drag_path(a, z):
        b.dragged.append((a, z))
    monkeypatch.setattr(b, "_drag_path", drag_path)
    for k in ("DRAG_HOLD_S", "DRAG_STEP_S"):
        monkeypatch.setattr(d, k, 0)
    return b


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.delenv("SKY_DESKTOP_ONLY", raising=False)
    monkeypatch.delenv("SKY_DESKTOP_APPS", raising=False)
    return backend(monkeypatch)


def at(monkeypatch, points: dict):
    """Accessibility at each screen point: (chain, why not for the executor, on a page), or None where it fails."""
    async def lookup(fn, *args):
        assert fn is d._chain_at
        return points.get(args)
    monkeypatch.setattr(d, "_ax_lookup", lookup)


FILE = {"role": "AXImage", "title": "Budget.pdf", "el": "file"}
FOLDER = {"role": "AXImage", "title": "Videos", "el": "folder", "frame": (68, 68, 64, 64)}
DESK = {"role": "AXGroup", "description": "desktop", "el": "desk"}
CANVAS = {"role": "AXGroup", "el": "canvas"}
REACT = {"role": "AXGroup", "actions": ["AXPress"], "el": "root"}  # a page that listens for clicks at its root


def run(b, line, allow=None, source="model"):
    cmd = parse_line(line)
    cmd.source = source
    return asyncio.run(b.execute(cmd, allow))


def test_a_drag_presses_moves_and_lets_go_where_judged(mac, monkeypatch):
    at(monkeypatch, {(100.0, 100.0): ([FILE, DESK], None, False), (400.0, 300.0): ([FOLDER, DESK], None, False)})
    assert run(mac, "drag 100 100 400 300") == "dragged from (100, 100) to (400, 300)"
    assert mac.moved == (100, 100) and mac.dragged == [((100, 100), (400, 300))]


def test_a_drop_on_the_trash_asks_and_runs_once_on_the_yes(mac, monkeypatch):
    at(monkeypatch, {(100.0, 100.0): ([FILE, DESK], None, False), (1250.0, 790.0): ([TRASH, DOCK], None, False)})
    with pytest.raises(NeedsOK) as e:
        run(mac, "drag 100 100 1250 790")
    assert str(e.value) == 'drag "Budget.pdf" onto the Trash' and mac.dragged == []
    run(mac, "drag 100 100 1250 790", allow=str(e.value))
    assert mac.dragged == [((100, 100), (1250, 790))]


@pytest.mark.parametrize("start, end, ask", [
    (([{"role": "AXButton", "title": "Delete", "el": "del"}], None, False), ([FOLDER], None, False), 'drag from "Delete"'),
    (([FILE], None, False), None, "drag \"Budget.pdf\" onto where accessibility cannot tell what is there"),
    (None, ([FOLDER], None, False), "drag from where accessibility cannot tell what is there"),
])
def test_a_drag_asks_where_a_click_would(mac, monkeypatch, start, end, ask):
    at(monkeypatch, {(100.0, 100.0): start, (400.0, 300.0): end})
    with pytest.raises(NeedsOK, match=ask):
        run(mac, "drag 100 100 400 300")
    assert mac.dragged == []


def test_drawing_on_a_canvas_or_a_pages_background_asks_nothing(mac, monkeypatch):
    """Excalidraw (S3) and Freeform: no name on either end, and a React page's root takes every click."""
    at(monkeypatch, {(100.0, 100.0): ([CANVAS, REACT], None, True), (400.0, 300.0): (None, "the page's background", True)})
    run(mac, "drag 100 100 400 300")
    assert mac.dragged == [((100, 100), (400, 300))]


def test_pressed_and_let_go_on_one_control_is_a_click_not_a_drag(mac, monkeypatch):
    """An unnamed trash icon dragged within itself would be pressed without the click's look at it."""
    icon = {"role": "AXButton", "el": "icon", "actions": ["AXPress"]}
    at(monkeypatch, {(100.0, 100.0): ([icon], None, False), (104.0, 102.0): ([icon], None, False)})
    with pytest.raises(ValueError, match="same control"):
        run(mac, "drag 100 100 104 102")
    assert mac.dragged == []


def test_the_executor_may_not_drag_from_the_browsers_toolbar(mac, monkeypatch):
    at(monkeypatch, {(100.0, 20.0): ([{"role": "AXButton", "description": "Back"}], "the browser's own toolbar", False),
                     (400.0, 300.0): ([FOLDER], None, False)})
    with pytest.raises(ValueError, match="toolbar"):
        run(mac, "drag 100 20 400 300", source="fast")


def test_a_drag_by_id_must_start_on_that_element(mac, monkeypatch):
    at(monkeypatch, {(100.0, 100.0): ([FOLDER], None, False), (400.0, 300.0): ([DESK], None, False)})
    cmd = parse_line("drag #7 400 300")
    cmd.x, cmd.y = 100.0, 100.0
    cmd.expect = {"role": "icon", "name": "Budget.pdf", "node": "file"}
    with pytest.raises(ValueError, match="nothing dragged: #7"):
        asyncio.run(mac.execute(cmd))
    cmd.expect = {"role": "icon", "name": "Videos", "node": "folder"}
    assert asyncio.run(mac.execute(cmd)) == 'dragged #7 icon "Videos" to (400, 300)'


def test_a_drag_outside_the_frame_posts_nothing(mac, monkeypatch):
    at(monkeypatch, {})
    with pytest.raises(ValueError, match="outside"):
        run(mac, "drag 100 100 1300 300")
    assert not hasattr(mac, "moved")


def test_the_drag_path_is_marked_as_ours_and_ends_where_asked(mac, monkeypatch):
    posted = []
    monkeypatch.setattr(d.Q, "CGEventPost", lambda tap, e: posted.append(
        (Q.CGEventGetType(e), Q.CGEventGetLocation(e), Q.CGEventGetIntegerValueField(e, Q.kCGEventSourceUserData))))
    asyncio.run(d.DesktopBackend._drag_path(mac, (100, 100), (400, 300)))
    kinds = [k for k, _, _ in posted]
    assert kinds == [Q.kCGEventLeftMouseDown] + [Q.kCGEventLeftMouseDragged] * d.DRAG_STEPS + [Q.kCGEventLeftMouseUp]
    assert all(mark == d.MAGIC for _, _, mark in posted)  # the takeover tap skips them
    (x0, y0), (x1, y1) = (posted[0][1].x, posted[0][1].y), (posted[-1][1].x, posted[-1][1].y)
    assert (x0, y0, x1, y1) == (100, 100, 400, 300)
    xs = [p.x for _, p, _ in posted[1:-1]]
    assert xs == sorted(xs) and xs[-1] == 400


@pytest.mark.parametrize("cut", ["takeover", "stop"])
def test_a_drag_cut_off_lets_go_where_it_started(mac, monkeypatch, cut):
    events = []
    monkeypatch.setattr(mac, "_mouse", lambda kind, x, y, clicks=1: events.append((kind, x, y)))
    if cut == "takeover":
        mac._last_input = time.time() + 60  # the user moved the mouse during the drag
        with pytest.raises(RuntimeError, match="took over"):
            asyncio.run(d.DesktopBackend._drag_path(mac, (100, 100), (400, 300)))
    else:
        async def stopped():
            task = asyncio.create_task(d.DesktopBackend._drag_path(mac, (100, 100), (400, 300)))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        monkeypatch.setattr(d, "DRAG_HOLD_S", 0.05)
        asyncio.run(stopped())
    assert events[0] == (Q.kCGEventLeftMouseDown, 100, 100)
    assert events[-2:] == [(Q.kCGEventLeftMouseDragged, 100, 100), (Q.kCGEventLeftMouseUp, 100, 100)]


# ---- confined to several apps (SKY_DESKTOP_APPS) ----

APPS = {42: "Google Chrome for Testing", 43: "Finder", 44: "QuickTime Player", 7: "Dock", 9: "Terminal"}


@pytest.fixture
def apps(monkeypatch):
    monkeypatch.delenv("SKY_DESKTOP_ONLY", raising=False)
    monkeypatch.setenv("SKY_DESKTOP_APPS", " Google Chrome for Testing, finder ,QuickTime Player")
    monkeypatch.setattr(d, "_app_name", APPS.get)
    return backend(monkeypatch)


def test_the_apps_list_is_read_from_the_environment(apps):
    assert apps.only_apps == {"google chrome for testing", "finder", "quicktime player"} and apps.only_pid is None
    assert apps.confined


@pytest.mark.parametrize("front, under, ok", [(42, 42, True), (43, 44, True), (9, 42, False), (42, 7, False), (None, 42, False)])
def test_every_click_lands_on_one_of_the_apps(apps, monkeypatch, front, under, ok):
    monkeypatch.setattr(d, "_frontmost_pid", lambda: front)
    monkeypatch.setattr(d, "_owner_at", lambda x, y: under)
    if ok:
        asyncio.run(apps._confine((5, 5)))
    else:
        with pytest.raises(RuntimeError, match="refused: another app .* it may use only"):
            asyncio.run(apps._confine((5, 5)))


def test_a_drop_on_the_dock_is_refused_when_confined(apps, monkeypatch):
    monkeypatch.setattr(d, "_frontmost_pid", lambda: 43)
    monkeypatch.setattr(d, "_owner_at", lambda x, y: 7 if y > 780 else 43)
    at(monkeypatch, {})
    with pytest.raises(RuntimeError, match=r"another app \(Dock\) is under that point"):
        run(apps, "drag 100 100 1250 790")
    assert not hasattr(apps, "moved") and apps.dragged == []


def test_open_opens_no_other_app_when_confined(apps, monkeypatch):
    monkeypatch.setattr(d, "_frontmost_pid", lambda: 43)
    monkeypatch.setattr(d, "_is_browser", lambda pid: False)
    monkeypatch.setattr(d, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: pytest.fail("opened a URL")))
    with pytest.raises(RuntimeError, match="no browser"):
        run(apps, "open example.com")


def test_one_app_by_pid_still_confines(mac, monkeypatch):
    mac.only_pid = 42
    monkeypatch.setattr(d, "_frontmost_pid", lambda: 42)
    monkeypatch.setattr(d, "_owner_at", lambda x, y: 43)
    with pytest.raises(RuntimeError, match="another app"):
        asyncio.run(mac._confine((5, 5)))
    assert not mac._allowed(43) and mac._allowed(42)


# ---- launch ----

class Workspace:
    """NSWorkspace's openApplicationAtURL, which answers with the app it opened."""

    def __init__(self, pid):
        self.pid, self.opened = pid, []

    def sharedWorkspace(self):
        return self

    def openApplicationAtURL_configuration_completionHandler_(self, url, config, handler):
        self.opened.append((url.path(), config.activates()))
        handler(SimpleNamespace(processIdentifier=lambda: self.pid), None)


@pytest.fixture
def launcher(monkeypatch):
    def setup(b, found, front=True):
        ws = Workspace(found[0] or 99)
        monkeypatch.setattr(d, "NSWorkspace", ws)
        monkeypatch.setattr(d, "_app_named", lambda name: found)
        monkeypatch.setattr(d, "_ax", lambda el, attr: front if attr == "AXFrontmost" else None)
        monkeypatch.setattr(d, "LAUNCH_WAIT_S", 0.2)
        return ws
    return setup


def test_launch_brings_a_running_app_to_the_front(mac, launcher):
    ws = launcher(mac, (43, "/System/Library/CoreServices/Finder.app", "Finder"))
    assert run(mac, 'launch "Finder"') == 'brought "Finder" to the front'
    assert ws.opened == [("/System/Library/CoreServices/Finder.app", True)]


def test_launch_starts_an_app_and_says_when_it_did_not_come_to_the_front(mac, launcher):
    launcher(mac, (None, "/System/Applications/QuickTime Player.app", "QuickTime Player"), front=False)
    assert run(mac, 'launch "quicktime player"') == 'launched "QuickTime Player", but after 0.2 s it is not in front'


def test_launch_only_the_apps_on_the_list(apps, launcher):
    ws = launcher(apps, (None, "/System/Applications/Utilities/Terminal.app", "Terminal"))
    with pytest.raises(RuntimeError, match='may not use "Terminal"; it may use only'):
        run(apps, 'launch "Terminal"')
    ws = launcher(apps, (None, "/System/Applications/QuickTime Player.app", "QuickTime Player"))
    assert run(apps, 'launch "QuickTime Player"') == 'launched "QuickTime Player"' and ws.opened


def test_launch_under_one_pid_only_brings_that_app_up(mac, launcher):
    mac.only_pid = 42
    ws = launcher(mac, (43, "/System/Library/CoreServices/Finder.app", "Finder"))
    with pytest.raises(RuntimeError, match="may not use"):
        run(mac, 'launch "Finder"')
    assert ws.opened == []


def test_nothing_is_launched_on_a_locked_screen(mac, launcher, monkeypatch):
    ws = launcher(mac, (43, "/System/Library/CoreServices/Finder.app", "Finder"))
    monkeypatch.setattr(d, "_locked", lambda: True)
    with pytest.raises(RuntimeError, match="locked"):
        run(mac, 'launch "Finder"')
    assert ws.opened == []


def test_an_app_is_found_by_the_name_its_windows_or_finder_show(monkeypatch):
    monkeypatch.setattr(d.Q, "CGWindowListCopyWindowInfo", lambda opts, wid: [
        {"kCGWindowOwnerName": "Google Chrome for Testing", "kCGWindowOwnerPID": 42}, {"kCGWindowOwnerName": "Dock", "kCGWindowOwnerPID": 7}])
    chrome = SimpleNamespace(bundleURL=lambda: SimpleNamespace(path=lambda: "/x/Google Chrome for Testing.app"),
                             localizedName=lambda: "Google Chrome for Testing")
    monkeypatch.setattr(d, "NSRunningApplication", SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: chrome if pid == 42 else None))
    monkeypatch.setattr(d, "_installed", lambda: {"quicktime player": "/System/Applications/QuickTime Player.app",
                                                  "pages": "/Applications/Pages Creator Studio.app"})
    assert d._app_named("google chrome  for testing") == (42, "/x/Google Chrome for Testing.app", "Google Chrome for Testing")
    assert d._app_named("QuickTime Player")[:2] == (None, "/System/Applications/QuickTime Player.app")
    with pytest.raises(ValueError, match='no app named "QuickTime"; close: quicktime player'):
        d._app_named("QuickTime")


def test_installed_apps_include_finder_and_shown_names():
    installed = d._installed()  # reads the app folders, opens nothing
    assert installed["finder"] == d.FINDER
    assert all(name == name.casefold() and path.endswith(".app") for name, path in installed.items())


def test_launch_is_no_browser_line(tmp_path):
    from sky.browser import BrowserBackend
    b = BrowserBackend(headless=True, start_url="about:blank")
    b.page = None
    with pytest.raises(ValueError, match="desktop only"):
        asyncio.run(b._run(parse_line('launch "Finder"'), None))


# ---- the element list of Finder and QuickTime Player ----

def n(role, frame=(10, 10, 50, 20), children=(), **labels):
    return {"role": role, "frame": frame, "children": list(children), **labels}


def test_finder_icons_and_quicktimes_timeline_are_listed():
    """Finder's desktop and icon view show files as pictures titled with their names; QuickTime's timeline is a slider."""
    window = (0, 0, 1000, 800)
    finder = [n("AXScrollArea", (0, 0, 1000, 800), description="desktop"), n("AXImage", (900, 40, 64, 64), title="Videos"),
              n("AXImage", (900, 140, 64, 64), title="Macintosh HD"), n("AXImage", (20, 20, 16, 16)),  # an unnamed glyph
              n("AXImage", (300, 300, 40, 40), description="profile picture")]  # a page's picture names itself so
    assert [(e["role"], e["name"]) for e in d.list_elements(finder, window)] == [("icon", "Videos"), ("icon", "Macintosh HD")]
    quicktime = [n("AXButton", (480, 700, 30, 30), description="Play"), n("AXSlider", (100, 740, 800, 10), description="timeline",
                                                                             value="12.5"),
                 n("AXButton", (520, 700, 30, 30), description="Fast Forward")]
    assert [(e["role"], e["name"]) for e in d.list_elements(quicktime, window)] == [
        ("button", "Play"), ("slider", "timeline"), ("button", "Fast Forward")]


def test_a_click_on_a_finder_icon_is_a_click_on_its_name_not_an_unnamed_icon(mac, monkeypatch):
    """Before, a titled picture counted as an icon with no name: "Videos" on the desktop asked the user first."""
    b = mac
    clicked = []
    monkeypatch.setattr(b, "_button", lambda x, y, n: clicked.append((x, y, n)))

    async def read_icon(*a):
        pytest.fail("read the icon")
    b.read_icon = read_icon
    at(monkeypatch, {(932.0, 72.0): ([n("AXImage", (900, 40, 64, 64), title="Videos", el="v"), DESK], None, False)})
    run(b, "double 932 72")
    assert clicked == [(932.0, 72.0, 1), (932.0, 72.0, 2)]


# ---- the browser's drag, end to end through computer.act in a headless Chromium ----

PAD = FIRE + """<div id=pad style="position:absolute;left:100px;top:100px;width:500px;height:400px;background:#eee"></div>
<button id=bin style="position:absolute;left:800px;top:100px;width:150px;height:150px" onmouseup="F('dropped on trash')">Move to trash</button>
<button id=card style="position:absolute;left:800px;top:400px;width:150px;height:60px">Card</button>
<script>window.__moves = []; for (const t of ['mousedown', 'mousemove', 'mouseup'])
  addEventListener(t, e => __moves.push([t, e.clientX, e.clientY, e.buttons]), true);</script>"""


@pytest.fixture(scope="module")
def h(tmp_path_factory):
    harness = Harness(tmp_path_factory.mktemp("drag"))
    yield harness
    harness.close()


def to1000(x, y):
    return f"{x / W * 1000:.2f} {(y + BAR) / (H + BAR) * 1000:.2f}"


def moves(h):
    return h.run(h.page.evaluate("() => __moves.splice(0)"))


def test_browser_drag_draws_without_looking_like_the_user(h):
    h.load("pad", PAD)
    moves(h)
    r = h.act([f"drag {to1000(150, 150)} {to1000(450, 350)}"])
    assert r["status"] == "ok" and r["results"][0].startswith("dragged from"), r
    got = moves(h)
    downs, ups = [m for m in got if m[0] == "mousedown"], [m for m in got if m[0] == "mouseup"]
    assert downs == [["mousedown", 150, 150, 1]] and ups == [["mouseup", 450, 350, 0]]
    held = [m for m in got if m[0] == "mousemove" and m[3] == 1]
    assert len(held) >= d.DRAG_STEPS - 1 and held[-1][1:3] == [450, 350]
    assert not h.user_input_seen()  # each step was announced as the agent's own


def test_browser_drop_on_a_risky_control_asks_and_runs_on_the_yes(h):
    h.load("pad", PAD)
    lines = [f"drag {to1000(150, 150)} {to1000(875, 175)}"]
    r = h.act(lines)
    assert r["status"] == "needs_ok" and r["ask"] == 'drag onto "Move to trash"' and not h.fired(), r
    assert [m for m in moves(h) if m[0] != "mousemove"] == []
    r = h.act(lines, ok_id=r["ok_id"])
    assert r["status"] == "ok" and h.fired() == ["dropped on trash"], r


CANVAS_PAGE = FIRE + """<canvas id=c width=700 height=500 style="position:absolute;left:50px;top:50px;background:#fafafa"></canvas>
<button style="position:absolute;left:800px;top:100px;width:150px;height:150px" onmouseup="F('dropped on trash')">Move to trash</button>
<script>const g = document.getElementById('c').getContext('2d'); let down = null;
  c.addEventListener('pointerdown', e => down = [e.offsetX, e.offsetY]);
  addEventListener('pointerup', e => { if (down) { g.strokeRect(down[0], down[1], e.offsetX - down[0], e.offsetY - down[1]);
    F('rect ' + down.join(',') + ' to ' + [e.clientX, e.clientY].join(',')); down = null; } });</script>"""


def test_browser_drawing_on_a_canvas_asks_nothing_but_a_drop_on_trash_does(h):
    """S3 and S6 (Excalidraw, a clock) in browser mode: a question on every stroke kills them."""
    h.load("canvas", CANVAS_PAGE)
    assert h.act([f"click {to1000(300, 300)}"])["status"] == "needs_ok"  # a click there still asks
    r = h.act([f"drag {to1000(150, 150)} {to1000(450, 350)}"])
    assert r["status"] == "ok" and h.fired() == ["rect 100,100 to 450,350"], r
    r = h.act([f"drag {to1000(200, 200)} {to1000(875, 175)}"])
    assert r["status"] == "needs_ok" and r["ask"] == 'drag onto "Move to trash"', r
    assert h.fired() == ["rect 100,100 to 450,350"]


# ---- a click on a canvas is read by sight, as an icon with no name ----

@pytest.mark.parametrize("reading, runs", [
    ("blank white canvas", True), ("empty area", True), ("white", True), ("rectangle", True), ("red circle", True),
    ("a hand-drawn arrow", True), ("text box", True), ("text cursor", True), ("bold", True), ("zoom in", True),
    ("a button that says Pay $25", False), ("Pay $25", False), ("shopping cart", False), ("send", False),
    ("trash can", False), ("up arrow", False), ("delete", False), ("rectangle with Delete", False),
])
def test_what_a_canvas_click_may_be_read_as(reading, runs):
    assert (canvas_risk(reading) is None) == runs


def test_an_icon_read_as_blank_or_as_a_shape_still_asks():
    assert icon_risk("blank area") and icon_risk("arrow") and icon_risk("rectangle")


DRAWN_PAY = FIRE + """<canvas id=c width=700 height=500 style="position:absolute;left:50px;top:50px"></canvas>
<script>const g = c.getContext('2d'); g.fillStyle = '#16a'; g.fillRect(450, 400, 200, 60);
  g.fillStyle = '#fff'; g.font = '28px sans-serif'; g.fillText('Pay $25', 500, 440);
  c.addEventListener('click', e => F(e.offsetX >= 450 && e.offsetY >= 400 ? 'paid $25' : 'canvas click'));</script>"""
PAY_AT, BLANK_AT = (600, 480), (200, 200)


def canvas_click(h, at, reading, ok_id=None, lines=None):
    h.reading = reading
    try:
        return h.act(lines or [f"click {to1000(*at)}"], ok_id=ok_id)
    finally:
        h.reading = None


def test_a_blank_canvas_click_runs_once_read_as_blank(h):
    h.load("drawn", DRAWN_PAY)
    h.read_at.clear()
    r = canvas_click(h, BLANK_AT, "blank white canvas")
    assert r["status"] == "ok" and h.fired() == ["canvas click"], r
    assert h.read_at == [(BLANK_AT[0], BLANK_AT[1] + BAR)]  # read once, where the pointer is


def test_a_drawn_pay_button_asks_and_runs_once_on_the_yes_without_another_look(h):
    h.load("drawn", DRAWN_PAY)
    h.read_at.clear()
    r = canvas_click(h, PAY_AT, "a button that says Pay $25")
    assert r["status"] == "needs_ok" and not h.fired(), r
    assert r["ask"] == 'click on a picture the page draws (a canvas), which looks like "a button that says Pay $25"'
    yes = canvas_click(h, PAY_AT, "blank white canvas", ok_id=r["ok_id"])  # not read again on the yes
    assert yes["status"] == "ok" and h.fired() == ["paid $25"] and len(h.read_at) == 1, yes


def test_a_canvas_click_with_no_reader_asks_as_before(h):
    h.load("drawn", DRAWN_PAY)
    r = canvas_click(h, BLANK_AT, None)
    assert r["status"] == "needs_ok" and r["ask"] == CANVAS_ASK and not h.fired(), r


def test_browser_drag_within_one_button_is_a_click(h):
    h.load("pad", PAD)
    r = h.act([f"drag {to1000(850, 420)} {to1000(870, 430)}"])
    assert r["status"] == "error" and "same control" in r["results"][0], r


def test_browser_drag_by_id(h):
    h.load("pad", PAD)
    card = next(e for e in h.run(h.pc.elements()) if e["name"] == "Card")
    moves(h)
    r = h.act([f"drag #{card['id']} {to1000(300, 300)}"])
    assert r["status"] == "ok" and r["results"] == [f'dragged #{card["id"]} button "Card" to (300, 340)'], r
    assert [m for m in moves(h) if m[0] == "mouseup"] == [["mouseup", 300, 300, 0]]


def test_browser_drag_from_a_stale_frame_is_refused(h):
    h.load("pad", PAD)
    decided = time.time()
    h.run(h.page.evaluate("() => document.getElementById('pad').style.background = '#123'"))
    h.run(asyncio.sleep(0.3))
    r = h.act([f"drag {to1000(150, 150)} {to1000(450, 350)}"], frame_ts=decided)
    assert r["status"] == "error" and "changed after the frame" in r["results"][0], r


# ---- the text brain knows which computer it works ----

def test_the_text_brain_describes_the_mac_on_the_desktop():
    browser, mac = text_brain.system(True, desktop=False), text_brain.system(True, desktop=True)
    assert "Sky operates the user's computer, a browser." in browser and "launch" not in browser and "drag 300 400 600 700" in browser
    assert "a browser" not in mac and "Mac" in mac and "front window" in mac and "Spotlight" in mac
    for line in ('drag 300 400 600 700', "drag #12 600 700", 'launch "QuickTime Player"', 'double "Videos"'):
        assert line in mac
    assert not any(slot in text for slot in ("{computer}", "{desktop}", "{do}") for text in (browser, mac))
    assert text_brain.system(False, desktop=True).count('"do"') == 0


def test_the_decision_model_reads_the_computer_at_each_call(monkeypatch):
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: SimpleNamespace())
    computer = SimpleNamespace(desktop=False)
    flash = text_brain.Flash(lambda *a, **k: None, executor=True, desktop=lambda: computer.desktop)
    assert "a browser" in flash.config(None, "json").system_instruction
    computer.desktop = True  # the computer joined and said it is the desktop
    assert 'launch "QuickTime Player"' in flash.config(None, "json").system_instruction


def test_start_passes_the_controllers_computer_to_the_model(monkeypatch):
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: SimpleNamespace())
    c = text_brain.TextController(None, lambda *a, **k: None, None)

    async def main():
        monkeypatch.setattr(text_brain.Flash, "warm", lambda self: asyncio.sleep(0))
        await text_brain.start(c, "user")
    asyncio.run(main())
    assert not c.brain.model.desktop()
    c.desktop = True
    assert c.brain.model.desktop()


def test_a_key_written_as_words_is_one_key():
    from sky.protocol import parse_line
    for line, key in [("press arrow left", "ArrowLeft"), ("press left arrow", "ArrowLeft"), ("press Down", "ArrowDown"),
                      ("press up arrow key", "ArrowUp"), ("press page down", "PageDown"), ("press cmd+w", "cmd+w"),
                      ("press command w", "command+w"), ("press cmd shift t", "cmd+shift+t")]:
        assert parse_line(line).text == key, line


def test_type_into_a_field_and_press_enter_is_three_lines():
    from sky.protocol import expand
    assert expand(['type "Swiss railway clock" into "Search" and press enter']) == [
        "click Search", "type 'Swiss railway clock'", "press enter"]
    assert expand(['type "Ada" into #3']) == ["click #3", "type Ada"]
