"""After the user takes over the mouse or keyboard, nothing Gemini or the executor decides runs
until the user speaks again, and Gemini is told to wait instead of to go on."""

from __future__ import annotations

import asyncio
import time

from sky import agent
from tests.test_confirm import wire
from tests.test_nudges import ctrl  # noqa: F401 - the fixture


class Executor:
    def __init__(self) -> None:
        self.stopped = asyncio.Event()

    @property
    def busy(self) -> bool:
        return not self.stopped.is_set()

    def stop(self) -> None:
        self.stopped.set()

    async def run(self, goal, max_steps=None, repeat=False) -> str:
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
