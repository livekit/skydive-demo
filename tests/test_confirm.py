"""A step the computer holds back (needs_ok) runs only on the user's spoken yes to Gemini's
question, resent with the computer's ok_id; anything else the user says drops it."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from sky import agent
from tests.test_nudges import ctrl, real_sleep  # noqa: F401 - the fixture

SUBMIT = ['click "Submit registration"']
ASK = 'click "Submit registration" (a submit button)'


class Computer:
    """computer.act answers needs_ok to the first submit, ok to anything sent with an ok_id."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    async def perform_rpc(self, destination_identity, method, payload, response_timeout):
        req = json.loads(payload)
        self.payloads.append(req)
        if SUBMIT[0] in req["lines"] and "ok_id" not in req:
            return json.dumps({"status": "needs_ok", "ok_id": "ab12cd34", "ask": ASK,
                               "results": [f"needs the user's OK: {ASK}"], "timing": {}})
        return json.dumps({"status": "ok", "results": ["clicked"], "timing": {}})


def wire(c) -> Computer:
    comp = Computer()
    c.ctx = SimpleNamespace(room=SimpleNamespace(local_participant=comp))
    c.pump = SimpleNamespace(last_act=0.0, decision_ts=lambda now: now - 0.5)
    return comp


async def asked_then_heard(c, said: list[list[str]], answer_after_question: bool = True) -> str:
    """said: the user's answers, each a list of final transcripts said in one breath."""
    out = await c.act(SUBMIT)
    if answer_after_question:
        c.on_state("speaking")  # Gemini asks
    await real_sleep(0.01)
    for breath in said:
        c.speech_onset = time.time()
        await real_sleep(0.01)
        for text in breath:
            await c.on_transcript(text, final=True)
        await real_sleep(0.02)  # quiet: the answer is complete
    if not answer_after_question:
        c.on_state("speaking")
    await real_sleep(0.05)
    return out


@pytest.mark.parametrize("said, runs", [
    ([["Yes, submit it."]], True),
    ([["Okay."]], True),
    ([["Yes.", "Go ahead."]], True),
    ([["No, don't submit it."]], False),
    ([["Yes,", "but change the email first."]], False),  # Deepgram ends "Yes," at the pause
    ([["Wait."]], False),
    ([["Go back."]], False),  # other speech drops it, and a later yes finds nothing to confirm
    ([["Hmm, what?"], ["Yes."]], False),
    ([], False),
])
def test_runs_only_on_a_yes_to_the_question(ctrl, said, runs, monkeypatch):
    monkeypatch.setattr(agent, "ANSWER_GAP_S", 0.01)
    comp = wire(ctrl)
    out = asyncio.run(asked_then_heard(ctrl, said))
    assert 'Ask them exactly: "Should I click "Submit registration" (a submit button)?"' in out
    resent = [p for p in comp.payloads if "ok_id" in p]
    assert bool(resent) == runs
    if runs:
        assert resent == [{**resent[0], "lines": SUBMIT, "ok_id": "ab12cd34"}] and resent[0]["source"] == "model"
        assert ctrl.session.replies[-1].startswith("The user said yes")
    assert ctrl.pending is None or not said


def test_a_yes_before_the_question_does_not_count(ctrl):
    comp = wire(ctrl)
    asyncio.run(asked_then_heard(ctrl, [["Yes."]], answer_after_question=False))
    assert not [p for p in comp.payloads if "ok_id" in p] and ctrl.pending is None


def test_speech_from_before_the_refusal_is_not_the_answer(ctrl):
    comp = wire(ctrl)

    async def main():
        ctrl.speech_onset = time.time()  # the user was still talking when the step was refused
        await asyncio.sleep(0.01)
        await ctrl.act(SUBMIT)
        ctrl.on_state("speaking")
        await ctrl.on_transcript("and then submit it", final=True)
    asyncio.run(main())
    assert ctrl.pending and ctrl.pending["ok_id"] == "ab12cd34" and len(comp.payloads) == 1


def test_gemini_repeating_the_step_waits_for_the_yes(ctrl):
    comp = wire(ctrl)

    async def main():
        await ctrl.act(['click "Full name"', 'type "Ada"', *SUBMIT])
        return await ctrl.act(SUBMIT)  # the held-back line alone
    out = asyncio.run(main())
    assert len(comp.payloads) == 1 and "Should I" in out


def test_gemini_acting_on_the_yes_does_not_run_it_twice(ctrl, monkeypatch):
    monkeypatch.setattr(agent, "ANSWER_GAP_S", 0.05)
    comp = wire(ctrl)

    async def main():
        await ctrl.act(SUBMIT)
        ctrl.on_state("speaking")
        await real_sleep(0.01)
        ctrl.speech_onset = time.time()
        await ctrl.on_transcript("Yes.", final=True)
        during = await ctrl.act(SUBMIT)  # Gemini heard the yes too
        await real_sleep(0.15)
        return during, await ctrl.act(SUBMIT)
    during, after = asyncio.run(main())
    assert "runs by itself" in during and after.startswith("Already done") and len(comp.payloads) == 2
