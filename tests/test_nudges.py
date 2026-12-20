"""The agent's nudges without a model: when it must ask Gemini to go on, and when it must not."""

from __future__ import annotations

import asyncio
import time

import pytest

from sky import agent

real_sleep = asyncio.sleep


class Session:
    def __init__(self) -> None:
        self.replies: list[str] = []

    def generate_reply(self, instructions: str) -> None:
        self.replies.append(instructions)

    def interrupt(self) -> None:
        pass


@pytest.fixture
def ctrl(monkeypatch):
    monkeypatch.setattr(agent.asyncio, "sleep", lambda s: real_sleep(0))
    monkeypatch.setattr(agent.delegate, "start", lambda task, on_done: "job")
    c = agent.Controller(None, lambda *a, **kw: None, None)
    c.session = Session()
    return c


def heard_request(c, ago: float) -> None:
    """The user started a request `ago` seconds ago and the model went quiet before that."""
    now = time.time()
    c.speech_onset = now - ago
    c.state, c.state_at = "listening", now - ago - 1


def test_unanswered_turn_is_nudged_once(ctrl):
    async def main():
        heard_request(ctrl, 4)
        ctrl.on_user_turn()
        await real_sleep(0.05)
        ctrl.on_user_turn()
        await real_sleep(0.05)
    asyncio.run(main())
    assert ctrl.session.replies == ["Answer the user's last request now."]


@pytest.mark.parametrize("after", ["thinking", "spoke", "acted", "instant", "stopped"])
def test_answered_turn_is_left_alone(ctrl, after):
    async def main():
        heard_request(ctrl, 4)
        now = time.time()
        if after == "thinking":
            ctrl.on_state("thinking")
        elif after == "spoke":
            ctrl.speaking_at = now - 1
        elif after == "acted":
            ctrl.last_act_at = now - 1
        elif after == "instant":
            ctrl.instant = ({"scroll down"}, now - 3)
        else:
            ctrl.paused = True
        ctrl.on_user_turn()
        await real_sleep(0.05)
    asyncio.run(main())
    assert "Answer the user's last request now." not in ctrl.session.replies


@pytest.mark.parametrize("handed_off", [False, True])
def test_hand_off_draws_no_announced_step_nudge(ctrl, handed_off, monkeypatch):
    monkeypatch.setattr(agent, "SPEAK", True)
    async def main():
        heard_request(ctrl, 3)
        ctrl.on_state("speaking")
        if handed_off:
            ctrl.hand_off("write a script")
        ctrl.said = (ctrl.speaking_at, "I'll have Claude Code write that script.")
        ctrl.on_state("listening")
        await real_sleep(0.05)
    asyncio.run(main())
    assert (agent.NUDGE in ctrl.session.replies) != handed_off


@pytest.mark.parametrize("reported", [False, True])
def test_spoken_report_draws_no_nudge(ctrl, reported, monkeypatch):
    monkeypatch.setattr(agent, "SPEAK", True)
    async def main():
        ctrl.hand_off("write a script")
        ctrl.nudged_at -= 10  # the hand-off was 10 s ago
        heard_request(ctrl, 3)  # and since then the user said something that needed no act
        if reported:
            await ctrl._handed_back({"id": "job", "task": "write a script", "state": "done", "seconds": 15,
                                     "summary": "I wrote it.", "files": ["a.py"], "dir": "/tmp"})
        ctrl.on_state("speaking")
        ctrl.said = (ctrl.speaking_at, "Let me know if you want changes.")
        ctrl.on_state("listening")
        await real_sleep(0.05)
    asyncio.run(main())
    assert (agent.NUDGE in ctrl.session.replies) != reported


@pytest.mark.parametrize("acted", [False, True])
def test_silent_turn_after_a_step_draws_a_nudge(ctrl, acted):
    async def main():
        heard_request(ctrl, 3)
        if acted:
            ctrl.last_act_at = time.time() - 1
        ctrl.on_state("thinking")
        ctrl.on_state("listening")
        await real_sleep(0.05)
    asyncio.run(main())
    assert (agent.NUDGE in ctrl.session.replies) == acted
