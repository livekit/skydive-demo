"""A step the computer holds back (needs_ok) runs only on the user's spoken yes to Gemini's
question, resent with the computer's ok_id. The answer is all the user says until they are quiet
and its last transcript is in, and only a plain yes counts."""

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
QUIET = 0.05  # ANSWER_QUIET_S in these tests
LATE = 0.12  # Deepgram's final for the last words, after the user went quiet (verify3: up to 0.36 s of 0.6)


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


async def say(c, finals: list[str], late: bool = False) -> None:
    """One breath: the user talks, goes quiet, and Deepgram's finals come in (late: after the quiet
    would already count as the end of the answer)."""
    c.on_voice(True, time.time())
    await real_sleep(0.01)
    c.on_voice(False, time.time())
    c.flushed_at = time.time()
    await real_sleep(LATE if late else 0.01)
    for text in finals:
        c.final_at = time.time()
        await c.on_transcript(text, final=True)


async def asked_then_heard(c, breaths: list[tuple[list[str], bool]], answer_after_question: bool = True) -> str:
    out = await c.act(SUBMIT)
    if answer_after_question:
        c.on_state("speaking")  # Gemini asks
    await real_sleep(0.01)
    for finals, late in breaths:
        await say(c, finals, late)
    if not answer_after_question:
        c.on_state("speaking")
    await real_sleep(QUIET + 0.1)
    return out


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(agent, "ANSWER_QUIET_S", QUIET)
    monkeypatch.setattr(agent, "FINAL_WAIT_S", 0.5)


def resent(comp) -> list[dict]:
    return [p for p in comp.payloads if "ok_id" in p]


@pytest.mark.parametrize("breaths", [
    [(["Yes, submit it."], False)],
    [(["Okay."], False)],
    [(["Yes."], False), (["Go ahead."], True)],
    [(["Sure, go ahead and submit it."], False)],
])
def test_a_plain_yes_runs_it_once(ctrl, quick, breaths):
    comp = wire(ctrl)
    out = asyncio.run(asked_then_heard(ctrl, breaths))
    assert 'Ask them exactly: "Should I click "Submit registration" (a submit button)?"' in out
    assert resent(comp) == [{**resent(comp)[0], "lines": SUBMIT, "ok_id": "ab12cd34", "source": "model"}]
    assert ctrl.session.replies[-1].startswith("The user said yes") and ctrl.pending is None


@pytest.mark.parametrize("breaths", [
    [(["Yes."], False), (["But wait."], True)],  # verify3: decided on "Yes." before "But wait." came
    [(["Okay."], False), (["Hold on."], True)],
    [(["Yes,", "but change the email first."], False)],
])
def test_words_after_the_yes_count(ctrl, quick, breaths):
    comp = wire(ctrl)
    asyncio.run(asked_then_heard(ctrl, breaths))
    assert not resent(comp)


# out/verify3/answer_probe.py: what a careful person would not take as a go-ahead
@pytest.mark.parametrize("answer", [
    "Okay, hold on.", "Yeah, hang on a second.", "Sure, one moment.", "Okay, let me check the email first.",
    "Can you confirm the email address first?", "Confirm the price first.", "Do it later.", "Is that okay?",
    "Okay so what does that do?", "Yes? Sorry, what was the question?", "Ok, actually, never mind.",
    "Yes, after I check it.", "Sure. Hmm, actually, leave it.", "Yeah, no.", "Yes, but wait.", "No, not yet.",
    "Wait.", "Go back.",
])
def test_anything_but_a_plain_yes_runs_nothing(ctrl, quick, answer):
    comp = wire(ctrl)
    asyncio.run(asked_then_heard(ctrl, [([answer], False)]))
    assert not resent(comp)


def test_a_hedge_is_asked_again_once(ctrl, quick):
    comp = wire(ctrl)

    async def main():
        await asked_then_heard(ctrl, [(["Okay, hold on."], False)])
        again = ctrl.session.replies[-1]
        ctrl.on_state("listening")
        ctrl.on_state("speaking")  # Gemini asks once more
        await real_sleep(0.01)
        await say(ctrl, ["Yes."])
        await real_sleep(QUIET + 0.1)
        return again
    again = asyncio.run(main())
    assert 'ask once more, in one short sentence: "Should I click "Submit registration"' in again
    assert len(resent(comp)) == 1


def test_a_second_hedge_drops_it(ctrl, quick):
    comp = wire(ctrl)

    async def main():
        await asked_then_heard(ctrl, [(["Do it later."], False)])
        ctrl.on_state("listening")
        ctrl.on_state("speaking")
        await real_sleep(0.01)
        await say(ctrl, ["Maybe in a minute."])
        await real_sleep(QUIET + 0.1)
    asyncio.run(main())
    assert not resent(comp) and ctrl.pending is None and "nothing ran and it is dropped" in ctrl.session.replies[-1]


def test_a_no_drops_it_without_asking_again(ctrl, quick):
    comp = wire(ctrl)
    asyncio.run(asked_then_heard(ctrl, [(["No, not yet."], False)]))
    assert not resent(comp) and ctrl.pending is None and not any("once more" in r for r in ctrl.session.replies)


def test_a_yes_before_the_question_does_not_count(ctrl, quick):
    comp = wire(ctrl)
    asyncio.run(asked_then_heard(ctrl, [(["Yes."], False)], answer_after_question=False))
    assert not resent(comp) and ctrl.pending is None


def test_a_missing_final_ends_the_answer_after_a_while(ctrl, quick):
    # A cough after the yes: Deepgram sends nothing for it, and the yes still runs.
    comp = wire(ctrl)

    async def main():
        await asked_then_heard(ctrl, [(["Yes."], False)])
        ctrl.pending and await say(ctrl, [])
        await real_sleep(0.6)
    asyncio.run(main())
    assert len(resent(comp)) == 1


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


def test_gemini_acting_on_the_yes_does_not_run_it_twice(ctrl, quick):
    comp = wire(ctrl)

    async def main():
        await ctrl.act(SUBMIT)
        ctrl.on_state("speaking")
        await real_sleep(0.01)
        await say(ctrl, ["Yes."])
        during = await ctrl.act(SUBMIT)  # Gemini heard the yes too
        await real_sleep(QUIET + 0.1)
        return during, await ctrl.act(SUBMIT)
    during, after = asyncio.run(main())
    assert "runs by itself" in during and after.startswith("Already done") and len(comp.payloads) == 2
