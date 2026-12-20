"""The caption over the desktop (sky/overlay.py), what the computer feeds it, and how Sky's frames leave it out but
show what Sky drew. Nothing here opens a window or captures the screen."""

import asyncio
import io
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from livekit import rtc

from sky import desktop as d
from sky import marks
from sky import overlay as o
from sky.client import Computer
from sky.log import EventLog
from sky.protocol import RPC_ACT, RPC_HOLD, RPC_SHOW, RPC_STOP

ASK = "Should I delete the meeting with Sam?"


# ---- what the caption shows ----

def test_a_line_shows_for_a_few_seconds_then_fades():
    c = o.Caption()
    assert not c.feed({"kind": "sky", "text": "Opening  your\ncalendar."}, 0)
    assert c.view(1) == {"text": "Opening your calendar.", "ask": False, "you": "", "dot": "listening", "note": "", "style": {}}
    gone = o.SHOW_S + len("Opening your calendar.") / o.READ_CPS
    assert c.view(gone - 0.1)["text"] and not c.view(gone)["text"]


def test_a_question_chimes_once_and_stays_until_the_next_line():
    c = o.Caption()
    assert c.feed({"kind": "sky", "text": ASK}, 0)
    assert c.view(30) == {"text": ASK, "ask": True, "you": "", "dot": "asking", "note": "", "style": {}}
    assert not c.feed({"kind": "sky", "text": "Never mind."}, 31)
    assert c.view(31)["dot"] == "listening"
    assert c.feed({"kind": "ask", "text": "Which Sam do you mean"}, 40)  # asked, though with no question mark
    assert c.view(40 + o.ASK_S - 1)["ask"] and not c.view(40 + o.ASK_S)["text"]  # the computer's hold lapsed by then


@pytest.mark.parametrize("status", ["working", "stopped"])
def test_the_users_yes_or_stop_takes_the_question_down(status):
    c = o.Caption()
    c.feed({"kind": "sky", "text": ASK}, 0)
    c.feed({"kind": "status", "text": status}, 5)
    assert not c.view(5)["ask"] and c.view(5)["dot"] == status


def test_working_lingers_between_the_lines_of_a_task():
    c = o.Caption()
    c.feed({"kind": "status", "text": "working"}, 0)
    assert (c.view(0)["dot"], c.view(0)["note"]) == ("working", "Working…")
    c.feed({"kind": "status", "text": "listening"}, 1)
    assert c.view(1 + o.LINGER_S - 0.1)["dot"] == "working"
    assert (c.view(1 + o.LINGER_S)["dot"], c.view(1 + o.LINGER_S)["note"]) == ("listening", "")


def test_held_ends_working_at_once():
    c = o.Caption()
    c.feed({"kind": "status", "text": "working"}, 0)
    c.feed({"kind": "status", "text": "held"}, 1)
    assert c.view(1)["dot"] == "listening"


def test_a_stop_shows_for_a_moment_though_the_cut_command_then_ends():
    c = o.Caption()
    c.feed({"kind": "status", "text": "working"}, 0)
    c.feed({"kind": "status", "text": "stopped"}, 1)
    c.feed({"kind": "status", "text": "listening"}, 1.1)
    assert (c.view(1.2)["dot"], c.view(1.2)["note"]) == ("stopped", "Stopped")
    assert c.view(1 + o.STOPPED_S)["dot"] == "listening"
    c.feed({"kind": "status", "text": "stopped"}, 10)
    c.feed({"kind": "status", "text": "working"}, 10.5)  # the next request runs
    assert c.view(10.5)["dot"] == "working"


def test_the_users_words_go_after_their_final_or_a_while_without_one():
    c = o.Caption()
    c.feed({"kind": "you", "text": "open my", "final": False}, 0)
    assert c.view(o.YOU_S + 0.1)["you"] == "open my" and not c.view(2 * o.YOU_S)["you"]
    c.feed({"kind": "you", "text": "open my calendar", "final": True}, 10)
    assert c.view(10 + o.YOU_S - 0.1)["you"] == "open my calendar" and not c.view(10 + o.YOU_S)["you"]


def test_empty_or_unknown_messages_change_nothing():
    c = o.Caption()
    for msg in ({"kind": "sky", "text": "  "}, {"kind": "nope", "text": "x"}, {}):
        assert not c.feed(msg, 0)
    assert c.view(0) == o.Caption().view(0)


def test_a_restyled_line_stays_until_the_next_line_or_a_clear():
    c = o.Caption()
    c.feed({"kind": "sky", "text": "Yes, I can hear you", "style": {"color": "#ff3b30", "size": 48}}, 0)
    assert c.view(600)["text"] == "Yes, I can hear you" and c.view(600)["style"] == {"color": "#ff3b30", "size": 48}
    c.feed({"kind": "clear"}, 601)
    assert c.view(601) == o.Caption().view(601)
    c.feed({"kind": "sky", "text": "Red", "style": {"color": "#ff3b30"}}, 700)
    c.feed({"kind": "sky", "text": "Opening Excalidraw."}, 701)  # the next line, plain, fades as lines do
    assert c.view(702)["style"] == {} and not c.view(701 + o.SHOW_S + 2)["text"]


def test_stdin_is_handed_over_line_by_line_and_its_end_closes_the_caption(monkeypatch):
    calls = []
    monkeypatch.setattr(o.AppHelper, "callAfter", lambda f, *a: calls.append((f, a)))
    overlay = SimpleNamespace(take=lambda msg: None)
    o.read(io.BytesIO(b'{"kind": "sky", "text": "hi"}\nnot json\n{"kind": "you", "text": "yo"}\n'), overlay)
    assert calls == [(overlay.take, ({"kind": "sky", "text": "hi"},)), (overlay.take, ({"kind": "you", "text": "yo"},)),
                     (o.AppHelper.stopEventLoop, ())]


# ---- what the computer feeds it ----

class Reader:
    def __init__(self, text: str, final: bool = True, style: dict | None = None) -> None:
        self.text, self.info = text, SimpleNamespace(attributes={"lk.segment_id": "s1", "lk.transcription_final": str(final).lower(),
                                                                 **({"sky.style": json.dumps(style)} if style else {})})

    async def read_all(self) -> str:
        return self.text


def fed(out: io.BytesIO) -> list[dict]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


def computer(log: EventLog | None = None) -> tuple[Computer, io.BytesIO]:
    """A Computer without a room, its caption's stdin a buffer. Built inside a running loop: rtc.Room takes it."""
    pc, out = Computer(SimpleNamespace(kind="desktop"), "t-overlay", log or EventLog(None)), io.BytesIO()
    pc.overlay = SimpleNamespace(stdin=out, poll=lambda: None)

    async def publish_data(*_a, **_k):
        pass
    pc.room = SimpleNamespace(local_participant=SimpleNamespace(publish_data=publish_data))
    return pc, out


def test_skys_lines_and_the_users_words_go_to_the_caption():
    async def main():
        pc, out = computer()
        pc._on_transcript(Reader("Opening your calendar."), "agent-AJ_x7")
        pc._on_transcript(Reader("open my cal", final=False), "user")
        pc._on_transcript(Reader("hello"), "computer")  # neither Sky nor the user
        pc._on_transcript(Reader("  "), "agent-AJ_x7")
        await asyncio.sleep(0.01)
        return fed(out)

    assert asyncio.run(main()) == [{"kind": "sky", "text": "Opening your calendar.", "final": True},
                                   {"kind": "you", "text": "open my cal", "final": False}]


def call(method: str, payload: str = "") -> rtc.RpcInvocationData:
    return rtc.RpcInvocationData(request_id="r", caller_identity="agent-test", payload=payload, response_timeout=5, method=method)


def test_skys_line_restyled_goes_to_the_caption_and_the_log(tmp_path):
    async def main():
        pc, out = computer(EventLog(str(tmp_path / "client.jsonl")))
        for style in (None, {"color": "#ff3b30"}, {"size": 48}):
            pc._on_transcript(Reader("Yes, I can hear you", style=style), "agent-AJ_x7")
            await asyncio.sleep(0.01)
        await pc._rpc_show(call(RPC_SHOW, json.dumps({"clear": ["caption"]})))
        return fed(out)

    assert [(m["kind"], m.get("style")) for m in asyncio.run(main())] == [
        ("sky", None), ("sky", {"color": "#ff3b30"}), ("sky", {"color": "#ff3b30", "size": 48.0}), ("clear", None),
        ("marks", None)]
    log = [json.loads(line) for line in (tmp_path / "client.jsonl").read_text().splitlines()]
    assert [(e["kind"], e.get("color"), e.get("size"), e.get("id")) for e in log] == [
        ("caption", None, 15, None), ("caption", "#ff3b30", 15, None), ("caption", "#ff3b30", 48.0, None),
        ("mark_cleared", None, None, "caption")]
    assert all(e["drawn"] for e in log[:3]) and log[0]["ts"] <= log[-1]["ts"]


def test_what_sky_draws_goes_to_the_overlay_whole_and_each_item_is_logged(tmp_path):
    async def main():
        pc, out = computer(EventLog(str(tmp_path / "client.jsonl")))
        first = await pc._rpc_show(call(RPC_SHOW, json.dumps({"items": [
            {"type": "text", "text": "Ryan 0", "x": 300, "y": 120, "id": "ryan"}, {"type": "check", "x": 5, "y": 5},
            {"type": "line", "from": [1, 2]}]})))
        second = await pc._rpc_show(call(RPC_SHOW, json.dumps({"items": [{"type": "text", "text": "Ryan 1", "x": 300, "y": 120,
                                                                          "id": "ryan"}], "clear": ["m2"]})))
        return json.loads(first), json.loads(second), fed(out)

    first, second, sent = asyncio.run(main())
    assert first == {"shown": ['ryan text "Ryan 0" at 300,120', "m2 check at 5,5"], "cleared": [],
                     "errors": ["item 3 not drawn: line's to must be [x, y]"]}
    assert second == {"shown": ['ryan text "Ryan 1" at 300,120'], "cleared": ["m2"], "errors": []}
    assert [[i["id"] for i in msg["items"]] for msg in sent] == [["ryan", "m2"], ["ryan"]]
    log = [json.loads(line) for line in (tmp_path / "client.jsonl").read_text().splitlines()]
    assert [(e["kind"], e.get("id") or e.get("error")) for e in log] == [
        ("mark_shown", "ryan"), ("mark_shown", "m2"), ("mark_refused", "item 3 not drawn: line's to must be [x, y]"),
        ("mark_cleared", "m2"), ("mark_shown", "ryan")]
    assert log[-1]["text"] == "Ryan 1" and log[-1]["color"] == "#000000"


def test_with_the_overlay_off_nothing_is_drawn_and_the_agent_hears_why():
    async def main():
        pc, _ = computer()
        pc.overlay = None
        with pytest.raises(rtc.RpcError, match="overlay is off"):
            await pc._rpc_show(call(RPC_SHOW, json.dumps({"items": [{"type": "check", "x": 1, "y": 1}]})))
        assert pc.board.items == {}
    asyncio.run(main())


def test_the_computers_state_goes_to_the_caption():
    async def main():
        pc, out = computer()

        async def execute(cmd, allow):
            return "waited"
        pc.backend.execute = execute
        await pc._rpc_act(call(RPC_ACT, json.dumps({"cmd_id": "c1", "lines": ["wait 10"]})))
        await pc._rpc_hold(call(RPC_HOLD, "on"))
        await pc._rpc_hold(call(RPC_HOLD, "off"))
        await pc._rpc_stop(call(RPC_STOP, "web stop"))
        await pc._on_user_input("input", time.time())
        await pc._on_user_input("stop", time.time())  # Esc twice
        return [(m["kind"], m["text"]) for m in fed(out)]

    assert asyncio.run(main()) == [("status", s) for s in ("working", "listening", "held", "listening", "stopped", "stopped")]


def test_the_computer_goes_on_when_the_caption_dies(tmp_path):
    async def main():
        pc, _ = computer(EventLog(str(tmp_path / "client.jsonl")))
        pc.overlay = subprocess.Popen([sys.executable, "-c", "import sys; print(sys.stdin.readline(), end='')"],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        pc.show("sky", "first")
        assert json.loads(pc.overlay.stdout.read()) == {"kind": "sky", "text": "first"}
        pc.overlay.wait()
        pc.show("sky", "second")
        assert pc.overlay is None
        pc.show("sky", "third")
        await pc._rpc_stop(call(RPC_STOP, "web stop"))

    asyncio.run(main())
    gone = [json.loads(line) for line in (tmp_path / "client.jsonl").read_text().splitlines() if '"overlay_gone"' in line]
    assert [e["code"] for e in gone] == [0]


# ---- Sky's frames leave it out ----

def window(pid, title=""):
    return SimpleNamespace(owningApplication=lambda: SimpleNamespace(processID=lambda: pid), title=lambda: title)


def test_the_windows_of_a_process_but_what_sky_drew():
    mine, drawing, nobodys = window(7), window(7, marks.DRAWING_TITLE), SimpleNamespace(owningApplication=lambda: None)
    assert d.windows_of([window(1), nobodys, drawing, mine], 7) == [mine]
    assert d.windows_of([window(1), mine], None) == []


@pytest.mark.parametrize("appears", [True, False])
def test_capture_leaves_the_caption_out_once_its_window_is_up(monkeypatch, appears):
    b = d.DesktopBackend()
    b.hide_pid, b._stream = 4242, SimpleNamespace(updateContentFilter_completionHandler_="update")
    caption, other = window(4242), window(1)
    listings = iter([[other], [other], [other, caption] if appears else [other]] + [[other]] * d.HIDE_TRIES)
    asked, updates = [], []

    async def completion(method, *args):
        if method == "list":
            asked.append(1)
            return SimpleNamespace(windows=lambda: next(listings))
        updates.append((method, *args))

    monkeypatch.setattr(d, "SCK", SimpleNamespace(
        SCShareableContent=SimpleNamespace(getShareableContentWithCompletionHandler_="list"),
        SCContentFilter=SimpleNamespace(alloc=lambda: SimpleNamespace(
            initWithDisplay_excludingWindows_=lambda display, hidden: ("filter", display, hidden)))))
    monkeypatch.setattr(d, "_completion", completion)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(d.asyncio, "sleep", lambda s: real_sleep(0))
    asyncio.run(b._hide_later("display"))
    if appears:
        assert (len(asked), updates) == (3, [("update", ("filter", "display", [caption]))])
    else:
        assert (len(asked), updates) == (d.HIDE_TRIES, [])
