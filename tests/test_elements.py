"""The element list and clicks by #id, through computer.act in a headless Chromium (no LiveKit, no keys):
what is listed and how it is named, ids that stay with their element, stale ids refused, the safety gate
on ids and on clicks a model describes, and the agent's look by sight for an icon nothing names."""

from __future__ import annotations

import asyncio
import json
import re
import time
from types import SimpleNamespace

import pytest
from livekit import rtc

from sky import agent
from sky.backend import described_risk
from sky.browser import BAR, H, W
from sky.fast import FastExecutor
from sky.protocol import RPC_ELEMENTS, expand, parse_line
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
    assert r["status"] == "needs_ok" and r["ask"] == 'click "the trash icon"' and h.fired() == []
    assert h.act([line], ok_id=r["ok_id"])["status"] == "ok" and h.fired() == ["trashed"]


def test_a_description_counts_only_where_the_element_has_no_name(h):
    # The executor's "Delete the clip" goal rides on every unnamed click of it; a named one is judged by its name.
    h.load("page", PAGE)
    r = h.act([f"click #{ids(h)['Alpha']} 'Delete the clip'"])
    assert r["status"] == "ok" and h.fired() == ["alpha"]


def test_an_unnamed_arrow_described_as_forward_needs_no_ok(h):
    h.load("page", PAGE)
    r = h.act([f'click #{unnamed(h)[1]} "the forward arrow"'])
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
