"""After the user takes over the mouse or keyboard, nothing Gemini or the executor decides runs
until the user speaks again, and Gemini is told to wait instead of to go on."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

from sky import agent
from tests.test_confirm import wire
from tests.test_nudges import ctrl, real_sleep  # noqa: F401 - the fixture


class Executor:
    def __init__(self) -> None:
        self.stopped = asyncio.Event()

    @property
    def busy(self) -> bool:
        return not self.stopped.is_set()

    def stop(self) -> None:
        self.stopped.set()

    async def run(self, goal, max_steps=None, repeat=False, context="") -> str:
        await self.stopped.wait()
        return "stopped: not run: the user took over the mouse/keyboard after the frame you saw"


def test_takeover_stops_the_executor_and_gemini_waits(ctrl):
    comp = wire(ctrl)
    ctrl.fast = Executor()

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await asyncio.sleep(0.01)
        ctrl.take_over()
        await asyncio.sleep(0.01)
        return await ctrl.do("Click the blue button", True), await ctrl.act(['click "Blue"']), \
            await ctrl.send(['click "Blue"'], "fast", frame_ts=time.time())
    again, act, fast = asyncio.run(main())
    assert again == act == agent.TAKEN_OVER and fast["status"] == "nack" and comp.payloads == []
    assert ctrl.session.replies == [agent.TAKEN_OVER + " Tell the user in a few words that you will wait."]


def test_an_act_in_flight_reports_the_takeover(ctrl):
    comp = wire(ctrl)
    rpc = comp.perform_rpc

    async def slow(**kw):
        ctrl.take_over()  # the user moves the mouse while the command runs
        return await rpc(**kw)
    comp.perform_rpc = slow
    out = asyncio.run(ctrl.act(["open wikipedia.org"]))
    assert out.endswith("Then " + agent.TAKEN_OVER) and "next step" not in out


def test_speech_after_the_takeover_releases_it(ctrl):
    comp = wire(ctrl)

    async def main():
        ctrl.speech_onset = time.time()  # speech that began before the takeover
        await asyncio.sleep(0.01)
        ctrl.take_over()
        await ctrl.on_transcript("search for WebRTC", final=True)
        before = await ctrl.act(['click "Search"'])
        await asyncio.sleep(0.01)
        ctrl.speech_onset = time.time()
        await ctrl.on_transcript("now search", final=False)
        return before, await ctrl.act(['click "Search"'])
    before, after = asyncio.run(main())
    assert before == agent.TAKEN_OVER and after.startswith("ok") and len(comp.payloads) == 1


class Repeating(Executor):
    """A repeating goal that can be paused and given new words."""

    def __init__(self) -> None:
        super().__init__()
        self.repeat, self.paused, self.goals = True, False, []

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def retarget(self, goal) -> None:
        self.goals.append(goal)

    async def run(self, goal, max_steps=None, repeat=False, context="") -> str:
        self.stopped.clear()
        self.goals.append(goal)
        return await super().run(goal, max_steps, repeat)


class Rpcs:
    """The computer's RPCs as the agent sends them: (method, payload)."""

    def __init__(self, act_status: str = "ok") -> None:
        self.calls: list[tuple[str, str]] = []
        self.act_status = act_status

    async def perform_rpc(self, destination_identity, method, payload, response_timeout):
        self.calls.append((method, payload))
        return json.dumps({"status": self.act_status, "results": ["did it"], "timing": {}}) if method == "computer.act" \
            else "ok"


def wire_rpcs(c, comp: Rpcs) -> None:
    c.ctx = SimpleNamespace(room=SimpleNamespace(local_participant=comp))
    c.pump = SimpleNamespace(last_act=0.0, decision_ts=lambda now: now - 0.5)


def test_everyday_stop_ends_a_repeating_goal(ctrl):
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await asyncio.sleep(0.01)
        ctrl.speech_onset = time.time()
        await ctrl.on_transcript("Okay, stop", final=False)  # the interim is enough
        return await ctrl.do("Click the blue button", True)
    again = asyncio.run(main())
    assert not ctrl.fast.busy and ("computer.stop", "spoken stop") in comp.calls and again.startswith("The user said stop")


def test_gemini_can_stop(ctrl):
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await asyncio.sleep(0.01)
        return await ctrl.stop_tool()
    out = asyncio.run(main())
    assert out.startswith("Stopped") and not ctrl.fast.busy and ("computer.stop", "gemini stop") in comp.calls


def test_talking_holds_the_computer_until_the_words_are_in(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        ctrl.on_voice(False, time.time() - 1)  # quiet for a second
        ctrl.on_voice(True, time.time())
        await asyncio.sleep(0.01)
        held = [c for c in comp.calls if c[0] == "computer.hold"], ctrl.fast.paused
        ctrl.on_voice(False, time.time())
        ctrl.flushed_at = ctrl.final_at = time.time()
        await ctrl.on_transcript("Nice, keep going.", final=True)
        await real_sleep(0.1)
        return held
    held, paused = asyncio.run(main())
    assert held == [("computer.hold", "on")] and paused
    assert comp.calls[-1] == ("computer.hold", "off") and not ctrl.fast.paused and ctrl.fast.busy


def test_a_stop_said_while_held_wins(ctrl):
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        ctrl.on_voice(False, time.time() - 1)
        ctrl.on_voice(True, time.time())
        await asyncio.sleep(0.01)
        await ctrl.on_transcript("Stop.", final=False)
        await real_sleep(0.05)
    asyncio.run(main())
    assert [m for m, _ in comp.calls] == ["computer.hold", "computer.stop"] and not ctrl.fast.busy


def test_no_hold_with_nothing_running(ctrl):
    comp, ctrl.fast = Rpcs(), Repeating()
    ctrl.fast.stop()
    wire_rpcs(ctrl, comp)
    ctrl.on_voice(False, time.time() - 1)
    ctrl.on_voice(True, time.time())
    assert not comp.calls and not ctrl.fast.paused


def hear(c, text: str) -> None:
    """The user says `text` in one breath; Deepgram's final comes as they go quiet."""
    c.on_voice(True, time.time())
    c.on_voice(False, time.time())
    c.flushed_at = c.final_at = time.time()
    return c.on_transcript(text, final=True)


def test_hold_on_keeps_the_executor_waiting_through_the_stop(ctrl, monkeypatch):
    # verify4: "Hold on." 0.4 s "Stop." during T7 clicked during "Stop." 4 of 4: the hold was let go after
    # "Hold on." and, 0.4 s being too short a gap, not taken again.
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        await hear(ctrl, "Hold on.")
        await real_sleep(0.1)
        waited = ctrl.fast.paused
        ctrl.on_voice(True, time.time())  # "Stop." right after
        held = ctrl.hearing
        await ctrl.on_transcript("Stop.", final=False)
        await real_sleep(0.01)
        return waited, held
    waited, held = asyncio.run(main())
    assert waited and held and not ctrl.fast.busy and not ctrl.waiting
    assert comp.calls[0] == ("computer.hold", "on") and ("computer.hold", "off") not in comp.calls
    assert sorted(comp.calls[1:]) == [("computer.hold", "on"), ("computer.stop", "spoken stop")]


def test_after_hold_on_a_cough_is_no_go_ahead_but_words_are(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    monkeypatch.setattr(agent, "FINAL_WAIT_S", 0.05)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        await hear(ctrl, "Wait.")
        await real_sleep(0.1)
        ctrl.on_voice(True, time.time())  # a cough: no transcript
        ctrl.on_voice(False, time.time())
        ctrl.flushed_at = time.time()
        await real_sleep(0.15)
        after_cough = ctrl.fast.paused
        await hear(ctrl, "Okay, go on.")
        await real_sleep(0.1)
        return after_cough
    assert asyncio.run(main()) and not ctrl.fast.paused and ctrl.fast.busy
    assert comp.calls.count(("computer.hold", "off")) == 1 and comp.calls[-1] == ("computer.hold", "off")


def test_gemini_acting_after_hold_on_lets_the_computer_go(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        await hear(ctrl, "Hold on, click the red one instead.")
        await real_sleep(0.1)
        await ctrl.do("Click the red button every time it appears", True)
        await real_sleep(0.01)
    asyncio.run(main())
    assert [c for c in comp.calls if c[0] == "computer.hold"] == [("computer.hold", "on"), ("computer.hold", "off")]
    assert not ctrl.waiting and ctrl.fast.goals[-1] == "Click the red button every time it appears"


def test_a_command_cut_off_by_the_hold_is_no_stop(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    comp, ctrl.fast = Rpcs("nack"), Repeating()
    wire_rpcs(ctrl, comp)
    rpc = comp.perform_rpc

    async def cut(**kw):
        if kw["method"] == "computer.act":  # the user starts talking while the line runs
            ctrl.on_voice(False, time.time() - 1)
            ctrl.on_voice(True, time.time())
            asyncio.get_running_loop().call_later(0.03, lambda: ctrl.on_voice(False, time.time()))
        return await rpc(**kw)
    comp.perform_rpc = cut

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        return await ctrl.send(["click 1 1"], "fast", frame_ts=time.time())
    out = asyncio.run(main())
    assert out["status"] == "held"


def test_a_repeating_request_starts_from_the_users_words(ctrl):
    comp, ctrl.fast = Rpcs(), Repeating()
    ctrl.fast.stop()
    wire_rpcs(ctrl, comp)

    async def main():
        ctrl.speech_onset = time.time()
        await ctrl.on_transcript("Click the blue button every time", final=False)
        await asyncio.sleep(0.01)
        started = ctrl.fast.busy
        await ctrl.on_transcript("Click the blue button every time it appears.", final=True)
        act = await ctrl.act(['click "Go"'])
        do = await ctrl.do("Click the blue button every time it appears", True)  # Gemini, a second later
        return started, act, do
    started, act, do = asyncio.run(main())
    assert started and act.startswith("Not run: the executor already does") and do == agent.DO_STARTED
    assert ctrl.fast.goals == ["Click the blue button every time", "Click the blue button every time it appears."]
    assert ctrl.fast.busy and not ctrl.words_goal_at


def test_the_next_sentence_of_the_request_lets_the_hold_go_at_its_first_words(ctrl):
    comp, ctrl.fast = Rpcs(), Repeating()
    ctrl.fast.stop()
    wire_rpcs(ctrl, comp)

    async def main():
        ctrl.on_voice(True, time.time())
        await ctrl.on_transcript("Keep clicking every", final=False)
        await real_sleep(0.01)
        ctrl.final_at = time.time()
        await ctrl.on_transcript("Keep clicking every small link.", final=True)
        ctrl.on_voice(False, time.time() - 0.7)
        ctrl.on_voice(True, time.time())  # "Checkbox, or Undo link ..." after a breath
        held = ctrl.fast.paused
        await ctrl.on_transcript("Checkbox, or", final=False)  # still talking
        await real_sleep(0.05)
        return held
    assert asyncio.run(main()) and not ctrl.fast.paused and ctrl.fast.busy
    assert [c for c in comp.calls if c[0] == "computer.hold"] == [("computer.hold", "on"), ("computer.hold", "off")]
    assert ctrl.fast.goals[-1] == "Keep clicking every small link. Checkbox, or"


def test_a_stop_right_after_a_repeating_request_is_held_from_its_onset(ctrl):
    # verify5: "Stop." 0.4 s after the request, before Gemini's do, was not held; a click came 0.42 s after it.
    comp, ctrl.fast = Rpcs(), Repeating()
    ctrl.fast.stop()
    wire_rpcs(ctrl, comp)

    async def main():
        ctrl.on_voice(True, time.time())
        await ctrl.on_transcript("Click the blue button every", final=False)
        await real_sleep(0.01)
        ctrl.on_voice(False, time.time())
        ctrl.flushed_at = time.time()
        ctrl.on_voice(True, time.time())  # "Stop." before the request's own final is in
        held = ctrl.fast.paused and ctrl.hearing
        ctrl.final_at = time.time()
        await ctrl.on_transcript("Click the blue button every time it appears.", final=True)  # no part of the stop
        await real_sleep(0.02)
        still = ctrl.fast.paused and ctrl.hearing
        await ctrl.on_transcript("Stop.", final=False)
        return held, still
    held, still = asyncio.run(main())
    assert held and still and not ctrl.fast.busy
    assert comp.calls == [("computer.hold", "on"), ("computer.stop", "spoken stop")]


def test_a_breath_after_no_keeps_the_hold_until_the_stop(ctrl, monkeypatch):
    # verify5: "No." 0.5 s "Stop." let the hold go after "No.", and a click landed in the gap 2 of 6.
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    monkeypatch.setattr(agent, "LEAD_IN_QUIET_S", 0.3)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        await hear(ctrl, "No.")
        await real_sleep(0.1)
        held = ctrl.hearing and ctrl.fast.paused
        ctrl.on_voice(True, time.time())
        await ctrl.on_transcript("Stop.", final=False)
        return held
    assert asyncio.run(main()) and not ctrl.fast.busy
    assert ("computer.hold", "off") not in comp.calls and comp.calls[-1] == ("computer.stop", "spoken stop")


def test_words_about_something_else_let_the_hold_go_quickly(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        await hear(ctrl, "Stop playing the video.")
        await real_sleep(0.1)
    asyncio.run(main())
    assert not ctrl.fast.paused and not ctrl.waiting and comp.calls[-1] == ("computer.hold", "off")


def test_points_wait_until_the_request_is_said(ctrl):
    # Half a request ("Keep clicking every small") got the status counter clicked by its points.
    comp, ctrl.fast = Rpcs(), Repeating()
    ctrl.fast.stop()
    wire_rpcs(ctrl, comp)

    async def main():
        ctrl.on_voice(True, time.time())
        await ctrl.on_transcript("Keep clicking every small", final=False)
        await real_sleep(0.01)
        early = await ctrl.send(["click 15 73"], "fast", frame_ts=time.time()), \
            await ctrl.send(['click "Undo"'], "fast", frame_ts=time.time())
        ctrl.on_voice(False, time.time())
        ctrl.final_at = time.time()
        return early, await ctrl.send(["click 15 73"], "fast", frame_ts=time.time())
    (points, label), later = asyncio.run(main())
    assert points["status"] == "error" and label["status"] == later["status"] == "ok"


def test_an_instant_command_is_not_done_again_by_the_executor(ctrl):
    # Gemini answered "Scroll down." with do("scroll down") 1.5 s after it ran by itself (T3).
    comp, ctrl.fast = Rpcs(), Repeating()
    ctrl.fast.stop()
    wire_rpcs(ctrl, comp)

    async def main():
        ctrl.speech_onset = time.time()
        await ctrl.on_transcript("Scroll down.", final=True)
        return await ctrl.do("scroll down", False)
    assert asyncio.run(main()) == "Already done automatically." and not ctrl.fast.goals


def test_a_one_off_goal_waits_from_the_users_last_words(ctrl):
    # "No." "Wait." "Search for Raspberry Pi instead.": counted from "Wait.", the old plan ran on (T4).
    resumed: list[float] = []
    ctrl.fast = Repeating()
    ctrl.fast.repeat = False
    ctrl.fast.resume = lambda: resumed.append(ctrl.final_at)

    async def main():
        ctrl.last_act_at = time.time() - 5
        ctrl.speech_onset = time.time()
        for text in ("No.", "Wait.", "Search for Raspberry Pi instead."):
            ctrl.final_at = time.time()
            await ctrl.on_transcript(text, final=True)  # each schedules a resume; only the last may run
        await real_sleep(0.05)
        return ctrl.final_at
    last = asyncio.run(main())
    assert resumed == [last] and ctrl.fast.paused


def test_the_computer_stays_held_while_the_user_has_us_wait(ctrl, monkeypatch):
    # It lets a hold go by itself after 3 s; a spoken-stop run fails on any gap in the hold before the stop.
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    monkeypatch.setattr(agent, "HOLD_RENEW_S", 0.05)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        await hear(ctrl, "One sec.")
        await real_sleep(0.13)
        renewed = comp.calls.count(("computer.hold", "on"))
        await ctrl.stop_tool()
        await real_sleep(0.1)
        return renewed
    renewed = asyncio.run(main())
    assert renewed >= 3 and comp.calls[-1] == ("computer.stop", "gemini stop")


def test_the_computer_stays_held_while_the_user_talks_long(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "HOLD_RENEW_S", 0.05)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        ctrl.on_voice(True, time.time())  # and goes on talking
        await real_sleep(0.13)
        ctrl.hearing = 0.0
        await real_sleep(0.1)
    asyncio.run(main())
    assert 3 <= comp.calls.count(("computer.hold", "on")) <= 4


def test_a_cough_long_before_does_not_hide_the_next_words(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)
    comp, ctrl.fast = Rpcs(), Repeating()
    wire_rpcs(ctrl, comp)

    async def main():
        await ctrl.do("Click the blue button every time it appears", True)
        await real_sleep(0.01)
        ctrl.flushed_at = time.time() - 2  # a cough Deepgram sent no final for
        ctrl.on_voice(True, time.time())
        ctrl.on_voice(False, time.time())
        ctrl.final_at = time.time()
        await ctrl.on_transcript("Hold on.", final=True)
        await real_sleep(0.1)
    asyncio.run(main())
    assert ctrl.waiting and ctrl.fast.paused and ("computer.hold", "off") not in comp.calls
