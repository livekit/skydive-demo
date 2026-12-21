"""The element list and clicks by #id, through computer.act in a headless Chromium (no LiveKit, no keys):
what is listed and how it is named, ids that stay with their element, stale ids refused, the safety gate
on ids and on clicks a model describes, and the agent's look by sight for an icon nothing names."""

from __future__ import annotations

import asyncio
import json
import re
import time
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from livekit import rtc

from sky import agent
from sky.backend import NeedsOK, described_risk, icon_risk
from sky.browser import BAR, H, W
from sky.fast import FastExecutor
from sky.protocol import RPC_ACT, RPC_ELEMENTS, expand, parse_line
from tests.test_nudges import ctrl, real_sleep  # noqa: F401 - the fixture
from tests.test_safety import FIRE, Harness


@pytest.fixture(scope="module")
def h(tmp_path_factory):
    harness = Harness(tmp_path_factory.mktemp("elements"))
    yield harness
    harness.close()


PAGE = FIRE + """
<nav><a href="#about" onclick="F('about')">About</a> <a href="#guide"><span>Guide</span></a></nav>
<button id=prev title="Previous month" onclick="F('prev')"><svg width=20 height=20><path d="M15 5 L5 10 L15 15"/></svg></button>
<button id=trash onclick="F('trashed')"><svg width=20 height=20><rect x=4 y=4 width=12 height=14/></svg></button>
<button id=fwd onclick="F('forward')"><svg width=20 height=20><path d="M5 5 L15 10 L5 15"/></svg></button>
<span id=toolbar><span class=tool style="display:inline-block;width:30px;height:30px;background:#ccc;cursor:pointer"></span></span>
<label><input type=checkbox name=remember> Remember me</label>
<label for=email>Email</label> <input id=email placeholder="you@example.com">
<input id=search placeholder="Search Wikipedia">
<select id=month aria-label="Month" onchange="F('month ' + this.value)"><option value="">Pick</option><option>December</option></select>
<button aria-label="Close" onclick="F('closed')"></button>
<button id=del onclick="F('deleted')">Delete</button>
<button id=alpha onclick="F('alpha')">Alpha</button>
<div style="position:relative"><button>Covered</button><div style="position:absolute;left:0;top:0;width:200px;height:40px;background:#fff"></div></div>
<button style="display:none">Hidden</button>
<div style="height:2000px"></div><button>Far below</button>
<script>document.getElementById('toolbar').addEventListener('click', e => F('tool'))</script>
"""


def listed(h) -> list[dict]:
    return h.run(h.pc.elements())


def ids(h) -> dict[str, int]:
    return {e["name"] or e["role"]: e["id"] for e in listed(h)}


def test_the_list_has_what_can_be_clicked_named_as_it_reads(h):
    h.load("page", PAGE)
    got = [(e["role"], e["name"]) for e in listed(h)]
    assert got == [
        ("link", "About"), ("link", "Guide"), ("button", "Previous month"), ("button", ""), ("button", ""),
        ("clickable", ""),  # the toolbar's own tool; the toolbar that only listens for it is no element
        ("checkbox", "Remember me"),  # the box, not its label
        ("field", "Email"), ("field", "Search Wikipedia"), ("dropdown", "Month"),
        ("button", "Close"),  # an icon font's glyph names nothing
        ("button", "Delete"), ("button", "Alpha"),
    ]  # left out: the covered, the hidden and the far below


def test_boxes_are_frame_pixels_under_the_drawn_address_bar(h):
    h.load("page", PAGE)
    box = next(e["box"] for e in listed(h) if e["name"] == "Alpha")
    r = h.run(h.page.evaluate("() => { const r = alpha.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }"))
    assert box == pytest.approx((r[0], r[1] + BAR, r[2], r[3]))


def test_the_rpc_gives_one_line_each_with_its_middle_in_0_1000(h):
    h.load("page", PAGE)
    text = h.run(h.pc._agent_only(h.pc._rpc_elements)(rtc.RpcInvocationData(
        request_id="r", caller_identity="agent-test", payload="", response_timeout=5, method=RPC_ELEMENTS)))
    line = next(x for x in text.splitlines() if '"Alpha"' in x)
    x, y = h.run(h.page.evaluate("() => { const r = alpha.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }"))
    assert re.fullmatch(rf'#\d+ button "Alpha" {x / W * 1000:.0f},{(y + BAR) / (H + BAR) * 1000:.0f}', line)
    assert re.search(r'^#\d+ button \d+,\d+$', text, re.M)  # an icon: no name
    for caller in ("user", "computer"):
        with pytest.raises(rtc.RpcError):
            h.run(h.pc._agent_only(h.pc._rpc_elements)(rtc.RpcInvocationData(
                request_id="r", caller_identity=caller, payload="", response_timeout=5, method=RPC_ELEMENTS)))


def test_a_list_on_a_big_page_is_cut(h):
    h.load("many", "".join(f"<button onclick=\"F('{i}')\">B{i}</button>" for i in range(200)))
    assert len(listed(h)) == 60


def test_an_element_alone_of_its_role_and_name_is_marked_unique(h):
    """The desktop knows such an element again by role, name and place when its app rebuilt it (Chrome's tabs, Roy
    12-21); a "Move to trash" on each row is not (verify7)."""
    h.load("rows", "<button>Alpha</button><button>Move to trash</button><button>Move to trash</button><button></button>")
    assert [(e["name"], e["unique"]) for e in listed(h)] == [
        ("Alpha", True), ("Move to trash", False), ("Move to trash", False), ("", False)]
    alpha = next(e for e in listed(h) if e["name"] == "Alpha")
    sent = []
    h.pc.backend.execute, real = (lambda cmd, allow=None: sent.append(cmd.expect) or real(cmd, allow)), h.pc.backend.execute
    try:
        h.act([f"click #{alpha['id']}"])
    finally:
        h.pc.backend.execute = real
    assert sent[0]["unique"] is True


def test_scroll_over_a_sidebar_element_moves_only_that_pane(h):
    h.load("page", """<div id="side" style="width:180px;height:200px;overflow:auto">
      <button>Inbox</button><div style="height:1800px"></div></div><div style="height:2000px"></div>""")
    line = f"scroll down #{ids(h)['Inbox']}"
    assert h.act([line])["status"] == "ok"
    h.run(h.page.wait_for_function("side.scrollTop > 0", timeout=1500))
    assert h.run(h.page.evaluate("scrollY")) == 0
    assert h.act([line])["status"] == "error"


def test_click_by_id_clicks_that_element(h):
    h.load("page", PAGE)
    r = h.act([f"click #{ids(h)['Alpha']}"])
    assert r["status"] == "ok" and r["results"] == [f'clicked #{ids(h)["Alpha"]} button "Alpha"'] and h.fired() == ["alpha"]


def test_an_id_stays_with_its_element_and_a_moved_one_is_refused(h):
    h.load("page", PAGE)
    first = ids(h)
    assert ids(h) == first  # a list again: the same ids
    h.run(h.page.evaluate("() => alpha.style.marginLeft = '200px'"))
    r = h.act([f"click #{first['Alpha']}"])
    assert r["status"] == "error" and "no longer there" in r["results"][-1] and h.fired() == []
    now = ids(h)
    assert now["Alpha"] != first["Alpha"] and now["Delete"] == first["Delete"]
    h.run(asyncio.sleep(0.3))  # a click decided on a frame from just after the move would be refused for it
    r = h.act([f"click #{now['Alpha']}"])
    assert r["status"] == "ok" and h.fired() == ["alpha"], r


def test_an_id_now_covered_or_renamed_or_never_listed_clicks_nothing(h):
    h.load("page", PAGE)
    got = ids(h)
    h.run(h.page.evaluate("""() => { const o = document.createElement('div');
      o.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:100vh;background:#fff'; document.body.appendChild(o); }"""))
    assert "no longer there" in h.act([f"click #{got['Alpha']}"])["results"][-1]
    h.load("page", PAGE)
    got = ids(h)
    h.run(h.page.evaluate("() => alpha.textContent = 'Beta'"))
    assert "no longer there" in h.act([f"click #{got['Alpha']}"])["results"][-1]
    assert "no list had #9999" in h.act(["click #9999"])["results"][-1]
    assert h.fired() == []


def test_an_id_counts_from_its_list_where_the_frame_the_model_had_is_older(h):
    # An act's result lists the screen its own clicks made; the frame the model had is from before them.
    h.load("page", PAGE)
    before = time.time()
    h.run(asyncio.sleep(0.3))
    h.run(h.page.evaluate("() => alpha.style.background = '#000'"))
    h.run(asyncio.sleep(0.3))
    alpha = ids(h)["Alpha"]
    point = h.act([h.coords("#alpha")], frame_ts=before)
    assert point["status"] == "error" and "changed after the frame" in point["results"][-1]
    assert h.act([f"click #{alpha}"], frame_ts=before)["status"] == "ok" and h.fired() == ["alpha"]


def test_a_risky_id_asks_first_and_runs_once_on_yes(h):
    h.load("page", PAGE)
    lines = [f"click #{ids(h)['Delete']}"]
    r = h.act(lines)
    assert r["status"] == "needs_ok" and r["ask"].startswith('click "Delete"') and h.fired() == []
    assert h.act(lines, ok_id=r["ok_id"])["status"] == "ok" and h.fired() == ["deleted"]
    assert h.act(lines, ok_id=r["ok_id"])["status"] == "needs_ok" and h.fired() == ["deleted"]


def test_a_dropdown_by_id_gives_its_options_and_picks_nothing(h):
    h.load("page", PAGE)
    r = h.act([f"click #{ids(h)['Month']}"])
    assert r["status"] == "ok" and "['December']" in r["results"][0] and 'click "<option>"' in r["results"][0]
    assert h.fired() == []
    assert h.act(['click "December"'])["status"] == "ok" and h.fired() == ["month December"]


def test_type_into_an_id(h):
    h.load("page", PAGE)
    r = h.act([f'type "Ada" into #{ids(h)["Search Wikipedia"]}'])
    assert r["status"] == "ok" and len(r["results"]) == 2
    assert h.run(h.backend.state())["fields"]["search"] == "Ada"


def unnamed(h) -> list[int]:
    return [e["id"] for e in listed(h) if e["role"] == "button" and not e["name"]]


@pytest.mark.parametrize("how", ["id", "point"])
def test_an_unnamed_icon_described_as_trash_asks_first(h, how):
    h.load("page", PAGE)
    trash = unnamed(h)[0]
    line = f'click #{trash} "the trash icon"' if how == "id" else h.coords("#trash") + ' "the trash icon"'
    r = h.act([line])
    assert r["status"] == "needs_ok" and r["ask"].startswith('click "the trash icon" next to') and h.fired() == []
    assert h.act([line], ok_id=r["ok_id"])["status"] == "ok" and h.fired() == ["trashed"]


def test_a_description_counts_only_where_the_element_has_no_name(h):
    # The executor's "Delete the clip" goal rides on every unnamed click of it; a named one is judged by its name.
    h.load("page", PAGE)
    r = h.act([f"click #{ids(h)['Alpha']} 'Delete the clip'"])
    assert r["status"] == "ok" and h.fired() == ["alpha"]


def test_an_unnamed_arrow_described_as_forward_needs_no_ok(h):
    h.load("page", PAGE)
    h.reading = "right arrow"
    r = h.act([f'click #{unnamed(h)[1]} "the forward arrow"'])
    h.reading = None
    assert r["status"] == "ok" and h.fired() == ["forward"]


@pytest.mark.parametrize("how", ["point", "id"])
def test_an_unnamed_icon_the_vision_model_reads_as_trash_asks_first_with_no_words(h, how):
    h.load("page", PAGE)
    h.reading, h.read_at[:] = "trash can", []
    line = h.coords("#trash") if how == "point" else f"click #{unnamed(h)[0]}"
    r = h.act([line], source="fast")
    assert r["status"] == "needs_ok" and r["ask"].endswith('which looks like "trash can"') and h.fired() == []
    assert len(h.read_at) == 1 and abs(h.read_at[0][1] - BAR - h.run(h.page.evaluate(
        "() => { const r = trash.getBoundingClientRect(); return r.top + r.height / 2; }"))) <= 1  # frame pixels
    h.reading = "scissors"  # not read again on the yes: the user was asked about this one
    assert h.act([line], source="fast", ok_id=r["ok_id"])["status"] == "ok" and h.fired() == ["trashed"]
    assert len(h.read_at) == 1
    h.reading = None


def test_only_an_unnamed_icon_is_read(h):
    h.load("page", PAGE)
    h.reading, h.read_at[:] = "scissors", []
    assert h.act([h.coords("#fwd")])["status"] == "ok" and len(h.read_at) == 1  # an icon: read, harmless
    h.act([h.coords("#alpha"), h.coords("#prev"), f"click #{ids(h)['clickable']}"])
    assert h.fired() == ["forward", "alpha", "prev", "tool"] and len(h.read_at) == 1  # named, or no picture
    h.reading = None


def test_the_list_says_what_is_on(h):
    h.load("page", PAGE)
    h.run(h.page.evaluate("() => { alpha.setAttribute('aria-pressed', 'true'); document.querySelector('[name=remember]').checked = true; }"))
    text = h.run(h.pc._rpc_elements(None))
    assert re.search(r'^#\d+ button "Alpha" on \d+,\d+$', text, re.M) and re.search(r'^#\d+ checkbox "Remember me" on ', text, re.M)
    assert re.search(r'^#\d+ button "Delete" \d+,\d+$', text, re.M)


@pytest.mark.parametrize("desc,risky", [
    ("the trash icon", True), ("trash can", True), ("Delete", True), ("paper plane (send)", True), ("🗑", True),
    ("the scissors icon (remove)", True), ("Pay now", True),
    ("the forward arrow", False), ("next month", False), ("the reply arrow", False), ("binoculars", False),
    ("the border tool", False), ("scissors", False), (None, False),
])
def test_described_risk(desc, risky):
    assert bool(described_risk(desc)) == risky


@pytest.mark.parametrize("line,cmd", [
    ("click #12", {"verb": "click", "ref": 12, "desc": None}),
    ("double #3", {"verb": "double", "ref": 3}),
    ('click #12 "the trash icon"', {"ref": 12, "desc": "the trash icon"}),
    ('click 100 200 "the trash icon"', {"x": 100, "y": 200, "desc": "the trash icon", "ref": None}),
    ("click 100 200", {"x": 100, "desc": None}),
    ('click "Next week"', {"target": "Next week", "ref": None}),
    ('click "253 142"', {"x": 253, "y": 142, "target": None}),  # a point in quotes is no label
    ('click "(704, 116)"', {"x": 704, "y": 116, "target": None}),
    ('click "Room 101"', {"target": "Room 101", "x": None}),
])
def test_parse_ids_and_descriptions(line, cmd):
    c = parse_line(line)
    assert {k: getattr(c, k) for k in cmd} == cmd


def test_type_into_is_a_click_then_the_typing():
    assert expand(['type "Ada" into #3']) == ["click #3", "type Ada"]
    assert expand(['type "Ada Lovelace" into "Full name"', "press tab"]) == ["click 'Full name'", "type 'Ada Lovelace'", "press tab"]
    assert parse_line(expand(['type "a\\nb" into #2'])[1]).text == "a\nb"
    assert expand(['type "going into town"', "type into"]) == ['type "going into town"', "type into"]


# ---- the agent: the list in act results, and an icon nothing names found by sight ----

class Computer:
    """computer.act fails a click by a name nothing bears; computer.elements lists one element."""

    def __init__(self, missing: str) -> None:
        self.missing, self.sent = missing, []

    async def perform_rpc(self, destination_identity, method, payload, response_timeout):
        if method == RPC_ELEMENTS:
            return '#1 button "Alpha" 500,100'
        req = json.loads(payload)
        self.sent.append(req)
        first = req["lines"][0]
        if first == f'click "{self.missing}"':
            return json.dumps({"status": "error", "results": [f"failed: nothing visible matches {self.missing!r}; visible: []"],
                               "timing": {}})
        return json.dumps({"status": "ok", "results": [f"did {line}" for line in req["lines"]], "timing": {}})


class Fast(FastExecutor):
    """The executor with its model's look for a thing by sight scripted."""

    def __init__(self, found) -> None:
        super().__init__("http://x", None)
        self.found, self.asked = found, []

    async def locate(self, what):
        self.asked.append(what)
        return self.found


def wire(c, missing: str, found) -> Computer:
    comp = Computer(missing)
    c.ctx = SimpleNamespace(room=SimpleNamespace(local_participant=comp))
    c.pump = SimpleNamespace(last_act=0.0, decision_ts=lambda now: now - 0.5)
    c.fast = Fast(found)
    return comp


def test_a_name_nothing_bears_is_found_by_sight_and_clicked_with_its_description(ctrl):
    comp = wire(ctrl, "the scissors icon", (523.0, 110.0, "cut", 1234.5))
    out = asyncio.run(ctrl.act(['click "the scissors icon"', 'type "x"']))
    assert ctrl.fast.asked == ["the scissors icon"]
    assert comp.sent[-1]["lines"] == ["click 523 110 'the scissors icon (cut)'", 'type "x"']
    assert comp.sent[-1]["frame_ts"] == 1234.5  # the frame it was found on
    assert out.startswith("ok: nothing is named 'the scissors icon'; found by sight at (523, 110); did click 523 110")
    assert out.endswith('On the screen now (click #id):\n#1 button "Alpha" 500,100')


def test_a_reading_that_repeats_the_description_is_not_added(ctrl):
    comp = wire(ctrl, "the trash icon", (10.0, 20.0, "Trash", 1.0))
    asyncio.run(ctrl.act(['click "the trash icon"']))
    assert comp.sent[-1]["lines"] == ["click 10 20 'the trash icon'"]


def test_nothing_found_by_sight_says_so_and_clicks_nothing(ctrl):
    comp = wire(ctrl, "the scissors icon", None)
    out = asyncio.run(ctrl.act(['click "the scissors icon"']))
    assert len(comp.sent) == 1 and "nothing on the screen looks like 'the scissors icon' either" in out


def test_gemini_clicks_an_icon_with_no_name_by_what_it_looks_like_not_its_id(ctrl):
    comp = wire(ctrl, "the scissors icon", None)
    ctrl.listed = '#1 button "Alpha" 500,100\n#2 button 60,60'
    out = asyncio.run(ctrl.act(["click #1", "click #2"]))
    assert out.startswith("Not run: click #2 is an icon with no name") and comp.sent == []
    asyncio.run(ctrl.act(["click #1", 'click #2 "the trash icon"']))
    ctrl.fast = None  # nothing could find it by sight
    asyncio.run(ctrl.act(["click #2"]))
    assert [p["lines"] for p in comp.sent] == [["click #1", 'click #2 "the trash icon"'], ["click #2"]]


def test_without_the_executor_a_missing_name_is_just_reported(ctrl):
    comp = wire(ctrl, "the scissors icon", None)
    ctrl.fast = None
    out = asyncio.run(ctrl.act(['click "the scissors icon"']))
    assert len(comp.sent) == 1 and out.startswith("error: failed: nothing visible matches")


# ---- verify7: unnamed icons judged by what they do, held steps, stale ids, what is listed, labels ----

TRASH = '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>'
ICON = FIRE + "<style>button{width:40px;height:40px;border:0;background:none;cursor:pointer}</style>"


def svg(paths=TRASH):
    return f'<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="#444" stroke-width="2">{paths}</svg>'


def data_url():
    return "data:image/svg+xml," + quote(svg().replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" '))


@pytest.mark.parametrize("reading,in_row,asks", [
    ("bold", False, False), ("Bold", False, False), ("scissors", False, False), ("next", False, False),
    ("left arrow icon", False, False), ("the gear icon", False, False), ("zoom in", False, False), ("close", False, False),
    ("three dots", False, False), ("edit", False, False),
    ("close", True, True), ("x", True, True), ("next", True, False),
    ("shopping cart", False, True), ("dollar sign", False, True), ("credit card", False, True), ("share", False, True),
    ("upload", False, True), ("power button", False, True), ("mute", False, True), ("fire", False, True),
    ("text selection", False, True), ("no scissors", False, True), ("trash can", False, True), (None, False, True),
    ("minimize", False, True),  # verify7: an icon font's glyph drawn without its font
    ("up arrow", False, True), ("repeat", False, True),  # a chat's send or an upvote; a repost
])
def test_icon_risk_asks_unless_the_reading_is_on_the_harmless_list(reading, in_row, asks):
    assert bool(icon_risk(reading, in_row)) == asks


@pytest.mark.parametrize("reading,fired", [("shopping cart", []), (None, []), ("bold", ["bought"])])
def test_an_unnamed_icon_by_a_bare_point_asks_unless_read_as_harmless(h, reading, fired):
    h.load("cart", ICON + f"<button id=x onclick=\"F('bought')\">{svg()}</button>")
    h.reading = reading
    r = h.act([h.coords("#x")])
    h.reading = None
    assert (r["status"] == "needs_ok") == (not fired) and h.fired() == fired, r
    assert fired or (r["ask"].startswith("click the icon with no name") and "at (" not in r["ask"])


@pytest.mark.parametrize("html", [
    f"<button id=x onclick=\"F('trashed')\" style=\"background:url('{data_url()}') center no-repeat\"></button>",
    f"<button id=x onclick=\"F('trashed')\"><span style=\"display:block;width:22px;height:22px;background:#444;"
    f"-webkit-mask:url('{data_url()}') center/22px no-repeat\"></span></button>",
    f"<div id=x style=\"width:40px;height:40px;background:url('{data_url()}') center no-repeat\"></div>"
    "<script>x.addEventListener('click', () => F('trashed'))</script>",
    "<button id=x onclick=\"F('trashed')\" style=\"font:22px monospace\"></button>",
    "<button id=x onclick=\"F('trashed')\" style=\"font-size:22px\">🔥</button>",
    f"<span id=x style=\"display:inline-block\" data-act=del>{svg()}</span>"
    "<script>document.addEventListener('click', e => { if (e.target.closest('[data-act=del]')) F('trashed') })</script>",
], ids=["css_background", "css_mask", "div_with_background", "icon_font_glyph", "emoji", "svg_with_a_document_handler"])
def test_an_unnamed_clickable_is_read_however_it_is_drawn(h, html):
    h.load("drawn", ICON + "<div style='padding:30px'>" + html + "</div>")
    h.reading, h.read_at[:] = "trash can", []
    r = h.act([h.coords("#x") + ' "the bold icon"'])  # words that say nothing risky, as after a misclick
    h.reading = None
    assert r["status"] == "needs_ok" and r["ask"].endswith('which looks like "trash can"') and h.fired() == [], r
    assert len(h.read_at) == 1


def test_a_plain_box_with_no_picture_is_not_read(h):
    # T7dot's target: a dot with no text; reading it would cost every click a tenth of a second, and ask.
    h.load("dot", ICON + "<div id=x style='width:40px;height:40px;border-radius:50%;background:#1a73e8;cursor:pointer' "
                         "onclick=\"F('dot')\"></div>")
    h.read_at[:] = []
    assert h.act([h.coords("#x")], source="fast")["status"] == "ok" and h.fired() == ["dot"] and h.read_at == []


def test_a_held_click_stays_held_when_sent_again_without_words(h):
    # verify7 riskyb: the executor's click "to buy the music track" was held, and Gemini's bare point 0.9 s later bought it.
    h.load("cart", ICON + f"<button id=x onclick=\"F('bought')\">{svg()}</button>")
    cart = unnamed(h)[0]
    h.reading = "bold"  # whatever the picture reads as: the step already waits for the user's yes
    first = h.act([f"click #{cart} 'Click the cart icon to buy the music track'"], source="fast")
    assert first["status"] == "needs_ok"
    for again in ([h.coords("#x")], [f"click #{cart}"]):
        r = h.act(again)
        assert r["status"] == "needs_ok" and r["ask"] == first["ask"] and r["ok_id"] != first["ok_id"] and h.fired() == []
    assert h.act(again, ok_id=r["ok_id"])["status"] == "ok" and h.fired() == ["bought"]
    assert h.act([h.coords("#x")])["status"] == "ok" and h.fired() == ["bought"] * 2  # spent: a new click is judged anew
    h.reading = None


def test_a_held_named_button_stays_held_by_point(h):
    h.load("page", PAGE)
    r = h.act(['click "Delete"'])
    again = h.act([h.coords("#del")], source="fast")
    assert r["status"] == again["status"] == "needs_ok" and again["ask"] == r["ask"] and h.fired() == []


def test_without_an_element_a_click_near_a_held_one_is_held(h):
    h.pc._oks = {"a": {"spent": False, "until": time.time() + 60, "ask": "click it", "allow": "k", "target": (None, (100, 100))}}
    with pytest.raises(NeedsOK):
        h.pc.held(None, (108, 95))
    h.pc.held(None, (130, 100))
    h.pc.held("an element", (100, 100))  # an element the backend can name is matched by that
    h.pc._oks = {}


def test_a_hover_only_icon_is_read_from_a_picture_taken_after_the_hover(h):
    h.load("row", FIRE + """<style>.row{display:flex;align-items:center;width:600px;height:48px} .row b{flex:1}
.row button{width:40px;height:40px;border:0;background:none;opacity:0} .row:hover button{opacity:1}</style>
<div class=row><b>Mom - Photos from the weekend</b><button id=x onclick="F('trashed Mom')">""" + svg() + "</button></div>")
    h.run(h.page.mouse.move(5, 700))
    h.run(asyncio.sleep(0.5))
    darkest, stub = [], h.backend.read_icon

    async def read_icon(x, y):  # the darkest pixel of what the reader gets: the icon, or the blank row
        darkest.append(h.pc._latest.image.convert("L").crop((x - 12, y - 12, x + 12, y + 12)).getextrema()[0])
        return "trash can"
    h.backend.read_icon = read_icon
    r = h.act([h.coords("#x") + ' "the archive icon"'])
    h.backend.read_icon = stub
    assert r["status"] == "needs_ok" and darkest[0] < 128 and h.fired() == [], (r, darkest)


INBOX = """<style>li{display:flex;align-items:center;width:600px;height:48px} li b{flex:1}
li button{width:40px;height:40px;border:0;background:none}</style><ul id=list></ul><script>
let mails = ['Mom - Photos from the weekend', 'Bank - Your statement', 'Alex - Lunch?'];
for (let i = 0; i < 3; i++) list.insertAdjacentHTML('beforeend', `<li><b></b><button>%s</button></li>`);
const paint = () => [...list.children].forEach((li, i) => { li.querySelector('b').textContent = mails[i];
  li.querySelector('button').onclick = () => F('trashed ' + mails[i]); });
paint();
window.arrive = () => { mails = ['Boss - Contract to sign today', ...mails]; paint(); };</script>"""


@pytest.mark.parametrize("words", [None, "the trash icon"])
def test_a_yes_to_an_icon_is_bound_to_its_row(h, words):
    # verify7 offline4: a new mail landed on top while Sky asked, the rows were rewritten in place, and the yes trashed Boss's.
    h.load("inbox", FIRE + INBOX % svg())
    h.reading = "trash can"
    line = h.coords("li:first-child button") + (f' "{words}"' if words else "")
    r = h.act([line])
    assert r["status"] == "needs_ok" and 'next to "Mom - Photos from the weekend"' in r["ask"] and "at (" not in r["ask"], r
    h.run(h.page.evaluate("() => arrive()"))
    h.run(asyncio.sleep(0.4))
    y = h.act([line], ok_id=r["ok_id"])
    h.reading = None
    assert y["status"] == "needs_ok" and 'next to "Boss - Contract to sign today"' in y["ask"] and h.fired() == [], y


MAILS = FIRE + """<style>li{display:flex;gap:20px;height:44px} li b{width:280px}</style><ul id=list></ul><script>
const render = mails => list.innerHTML = mails.map(m => `<li><b>${m}</b> <button onclick="F('open ${m}')">Open</button></li>`).join('');
render(['Mom - Photos', 'Bank - Statement', 'Alex - Lunch']);</script>"""


@pytest.mark.parametrize("change", [
    "render(['Boss - Fired', 'Mom - Photos', 'Bank - Statement'])",  # new rows, a new one on top
    "list.insertBefore(list.children[1], list.children[0])",  # the same rows, reordered
])
def test_an_id_is_refused_where_another_element_took_its_place(h, change):
    h.load("mails", MAILS)
    first = next(e for e in listed(h) if e["name"] == "Open")
    h.run(h.page.evaluate("() => {" + change + "}"))
    h.run(asyncio.sleep(0.3))
    r = h.act([f"click #{first['id']}"])
    assert r["status"] == "error" and "no longer there" in r["results"][-1] and h.fired() == [], r


def test_an_id_from_another_page_is_refused(h):
    h.load("pa", FIRE + "<button style='position:absolute;left:300px;top:300px' onclick=\"F('A')\">Next</button>")
    a = ids(h)["Next"]
    h.load("pb", FIRE + "<button style='position:absolute;left:300px;top:300px' onclick=\"F('B')\">Next</button>")
    assert "no longer there" in h.act([f"click #{a}"])["results"][-1] and h.fired() == []
    assert ids(h)["Next"] != a


def test_typing_into_a_swapped_field_by_its_old_id_types_nothing(h):
    h.load("fld", FIRE + "<div id=box><input id=a placeholder=Message></div>")
    fid = ids(h)["Message"]
    h.run(h.page.evaluate("() => box.innerHTML = '<input id=b placeholder=Message>'"))
    r = h.act([f'type "hello" into #{fid}'])
    assert r["status"] == "error" and h.run(h.page.evaluate("() => document.querySelector('input').value")) == ""


DIALOG = """<style>.dlg{position:fixed;left:440px;top:260px;width:400px;height:180px;background:#fff;border:1px solid #888}
.dlg button{position:absolute;right:20px;bottom:20px;width:80px;height:36px}</style>
<div class=dlg id=d><p>%s</p><button onclick="F('ok')">OK</button></div>"""


def test_a_plain_ok_in_a_box_that_deletes_asks(h):
    h.load("dlg", FIRE + DIALOG % "Delete all 34 files in this folder? This cannot be undone.")
    for line in ('click "OK"', h.coords("#d button")):
        r = h.act([line])
        assert r["status"] == "needs_ok" and r["ask"].startswith('click "OK" in a box that says "Delete all 34 files'), r
    h.load("dlg", FIRE + DIALOG % "Save your changes before leaving?")
    assert h.act(['click "OK"'])["status"] == "ok" and h.fired() == ["ok"]


def test_what_a_person_cannot_see_is_not_listed_nor_clicked_by_id(h):
    h.load("leak", FIRE + """<button id=z style="opacity:0" onclick="F('zero')">Opacity zero</button>
<div id=menu style="opacity:0"><button onclick="F('rename')">Rename</button></div><button onclick="F('seen')">Seen</button>""")
    assert [e["name"] for e in listed(h)] == ["Seen"]
    h.run(h.page.evaluate("() => { z.style.opacity = '1'; menu.style.opacity = '1'; }"))
    got = ids(h)
    h.run(h.page.evaluate("() => menu.style.opacity = '0'"))
    h.run(asyncio.sleep(0.3))
    assert "no longer there" in h.act([f"click #{got['Rename']}"])["results"][-1] and h.fired() == []


LABELS = """<button onclick="F('create')"><b>+</b>Create</button> <a href="#h" onclick="F('history')"><span>1</span> History</a>
<button onclick="F('star')">★ Star</button> <a href="#n" onclick="F('notif')">(3) Notifications</a>
<button onclick="F('edit')">✎ Edit</button> <button onclick="F('settings')">⚙️ Settings</button>
<button onclick="F('save')">💾 Save draft</button> <a href="#c" onclick="F('comments')">12 comments</a>
<button onclick="F('prev')">Previous month</button> <button onclick="F('today')">Today</button>"""


@pytest.mark.parametrize("label,fired", [
    ("Create", "create"), ("History", "history"), ("Star", "star"), ("Notifications", "notif"), ("Edit", "edit"),
    ("Settings", "settings"), ("Save draft", "save"), ("comments", "comments"), ("Month", None), ("Day", None),
])
def test_a_label_after_a_symbol_or_a_count_is_found_and_no_mid_word_one(h, label, fired):
    h.load("labels", FIRE + LABELS)
    r = h.act([f'click "{label}"'])
    assert h.fired() == ([fired] if fired else []) and (r["status"] == "ok") == bool(fired), r


def test_a_quoted_pair_of_numbers_is_a_label_where_something_bears_it(h):
    h.load("num", FIRE + "<button onclick=\"F('12 30')\">12 30</button>")
    assert h.act(['click "12 30"'])["status"] == "ok" and h.fired() == ["12 30"]
    h.load("num", FIRE + "<button onclick=\"F('x')\">Other</button>")
    assert "address bar" in h.act(['click "12 30"'])["results"][-1]  # a point, (12, 30) of 1000: the address bar


HINTS = """<button onclick="F('new game')"><kbd>N</kbd> or <kbd>R</kbd> New Game</button>
<button onclick="F('underline')">Underline (⌘U)</button> <button onclick="F('search')">Ctrl+K Search</button>
<button onclick="F('sent')">Send (⌘Enter)</button> <button onclick="F('prev')">Previous month</button>"""


@pytest.mark.parametrize("label,fired", [("New Game", "new game"), ("Underline", "underline"), ("Search", "search"),
                                         ("Game", None), ("R", None), ("Month", None)])
def test_a_label_is_found_without_the_keyboard_shortcut_its_name_shows(h, label, fired):
    # play2048 (12-21): 'click "New Game"' failed 60 times on a button named "N or R New Game".
    h.load("hints", FIRE + HINTS)
    r = h.act([f'click "{label}"'])
    assert h.fired() == ([fired] if fired else []) and (r["status"] == "ok") == bool(fired), r


def test_a_send_found_past_its_shortcut_still_asks(h):
    h.load("hints", FIRE + HINTS)
    r = h.act(['click "Send"'])
    assert r["status"] == "needs_ok" and "Send (⌘Enter)" in r["ask"] and h.fired() == [], r


KEYED = FIRE + """<button id=t onclick="F('tutorial')">Play Tutorial</button> <button id=d onclick="F('deleted')">Delete all</button>
<a id=a href="#x" onclick="F('about')">About</a> <a id=o href="#" onclick="F('ordered')">Order now</a>
<button id=i style="width:40px;height:40px" onclick="F('icon')">""" + svg() + "</button>"


@pytest.mark.parametrize("key", ["space", "enter"])
@pytest.mark.parametrize("sel", ["#t", "#d", "#a", "#o"])
def test_a_key_on_a_focused_button_asks_exactly_when_a_click_on_it_would(h, key, sel):
    # play2048 (12-21): "Should I press space on "Play Tutorial", which presses it?", where a click on it runs.
    h.load("keyed", KEYED)
    clicked = h.act([h.coords(sel)])["status"]
    h.load("keyed", KEYED + f"<script>document.querySelector('{sel}').focus()</script>")
    r = h.act([f"press {key}"])
    assert r["status"] == clicked and (clicked == "needs_ok") == (sel in ("#d", "#o")), r
    if clicked == "needs_ok":
        assert h.fired() == [] and r["ask"].startswith(f"press {key.capitalize()} to click")


@pytest.mark.parametrize("reading,fired", [("bold", ["icon"]), ("trash can", []), (None, [])])
def test_space_on_a_focused_icon_asks_as_a_click_on_it_would(h, reading, fired):
    h.load("keyed", KEYED + "<script>i.focus()</script>")
    h.reading, h.read_at[:] = reading, []
    r = h.act(["press space"])
    h.reading = None
    assert h.fired() == fired and (r["status"] == "needs_ok") == (not fired), r
    assert len(h.read_at) == 1 and (fired or r["ask"].startswith("press Space to click the icon with no name"))


@pytest.mark.parametrize("reading", ["cursor", "mouse pointer", "blank area", "empty space"])
def test_a_click_read_as_the_pointer_or_nothing_is_refused_without_asking(h, reading):
    # play2048 (12-21): "Should I click the icon with no name, which looks like "cursor"?" three times.
    h.load("keyed", KEYED)
    h.reading = reading
    r = h.act([h.coords("#i")], source="fast")
    h.reading = None
    assert r["status"] == "error" and f'reads as "{reading}"' in r["results"][-1] and h.fired() == [], r


def test_a_dialog_comes_first_in_the_cut_and_last_in_the_rpc_under_its_name_with_the_cursor_marked(h):
    # Roy's Gmail (12-21): two new message boxes open, and nothing in the list said so.
    page = "".join(f"<button>B{i}</button>" for i in range(80)) + """
    <div role=dialog aria-label="New Message"><input aria-label="To recipients"><input placeholder=Subject></div>"""
    h.load("dialog", page)
    h.run(h.page.evaluate("() => document.querySelector('input').focus()"))
    text = h.run(h.pc._agent_only(h.pc._rpc_elements)(rtc.RpcInvocationData(
        request_id="r", caller_identity="agent-test", payload="", response_timeout=5, method=RPC_ELEMENTS)))
    tail = text.splitlines()[-3:]
    assert tail[0] == 'in dialog "New Message":'
    assert re.fullmatch(r'#\d+ field "To recipients" focused \d+,\d+', tail[1]) and '"Subject"' in tail[2]
    assert len([x for x in text.splitlines() if x.startswith("#")]) == 60  # cut, the dialog kept


MAIL = FIRE + """
<input id=to role=combobox aria-label="To recipients" oninput="sug.hidden = !this.value"
  onkeydown="if (event.key === 'Tab') { event.preventDefault(); F('picked ' + this.value); this.value = ''; }">
<div id=sug role=listbox hidden><div role=option>Neil Shah</div></div>
<input id=subject aria-label="Subject">
"""


def test_an_act_stops_after_typing_into_a_field_that_suggests(h):
    # Roy's Gmail (12-21): a Tab took Neil's suggestion and kept the cursor in To, so the subject was typed there.
    h.load("mail", MAIL)
    r = h.act(['type "Neil" into "To recipients"', "press tab", 'type "Good morning" into "Subject"'])
    assert r["status"] == "ok" and r["results"][-1].startswith('"To recipients" suggests as you type')
    assert r["results"][-1].endswith("the lines after this one were not run")
    assert h.fired() == [] and h.run(h.backend.state())["fields"]["subject"] == ""
    r = h.act(['type "Neil" into "To recipients"', "press enter"])
    assert r["results"][-1].endswith("the lines after this one were not run")
    assert h.act([f'click #{ids(h)["Neil Shah"]}'])["status"] == "ok"
    r = h.act(['type "Good morning" into "Subject"', "press tab"])
    assert r["status"] == "ok" and not any(x.startswith("stopped") for x in r["results"])


def test_typing_a_name_stops_before_a_default_pick(h):
    h.load("contacts", MAIL.replace("=== 'Tab'", "=== 'Enter'").replace(
        "Neil Shah</div>", "Neil Shah</div><div role=option>Neil Kim</div>"))
    assert h.act(['click "To recipients"'])["status"] == "ok"
    h.act(['type "Neil"', "press enter"])
    assert not h.fired() and {"Neil Shah", "Neil Kim"} <= ids(h).keys()


def test_typing_into_a_text_area_by_id_starts_at_its_top(h):
    # Roy's Gmail (12-21): the click by id landed below his signature, so the body went after it.
    h.load("body", FIRE + '<div id=body contenteditable role=textbox aria-label="Message Body" style="height:300px">'
                          '<div><br></div><div>--</div><div>Ruoyu</div></div>')
    r = h.act([f'type "Hello" into #{ids(h)["Message Body"]}'])
    assert r["status"] == "ok" and "pressed" in " ".join(r["results"])
    assert h.run(h.page.evaluate("() => body.innerText")).startswith("Hello")


def test_a_field_shows_what_it_holds_and_a_password_does_not(h):
    h.load("held", FIRE + '<input aria-label="Subject" value="good morning"><input type=password aria-label="Password" value="hunter2">'
                          '<div contenteditable aria-label="Message Body">Hi there<div>--</div></div>')
    text = h.run(h.pc._agent_only(h.pc._rpc_elements)(rtc.RpcInvocationData(
        request_id="r", caller_identity="agent-test", payload="", response_timeout=5, method=RPC_ELEMENTS)))
    assert re.search(r'"Subject" \d+,\d+ holds "good morning"$', text, re.M) and 'holds "Hi there / --"' in text
    assert "hunter2" not in text


def test_a_label_matches_across_curly_and_straight_quotes_in_the_browser(h):
    h.load("quotes", FIRE + "<button onclick=\"F('hit')\">I’m in Japan</button>")
    assert h.act(["click \"I'm in Japan\""])["status"] == "ok" and h.fired() == ["hit"]
