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
    monkeypatch.setattr(agent, "MID_ASK_S", QUIET)
    monkeypatch.setattr(agent, "FINAL_WAIT_S", 0.5)


def resent(comp) -> list[dict]:
    return [p for p in comp.payloads if "ok_id" in p]


@pytest.mark.parametrize("breaths", [
    [(["Yes, submit it."], False)],
    [(["Okay."], False)],
    [(["Yes."], False), (["Go ahead."], True)],
    [(["Sure, go ahead and submit it."], False)],
    [(["Sure thing."], False)],  # verify4: 7 of 24 plain yeses were not taken
    [(["Yes, I'm sure."], False)],
    [(["Yes, that's right."], False)],
    [(["Um, yeah, go ahead."], False)],
    [(["Yes, submit the form."], False)],
    [(["OK, do it now."], False)],
    [(["Yes."], False), (["Thanks."], True)],  # verify5: "Yes, thanks." ran nothing 7 of 7
    [(["Yes, submit."], False)],
    [(["Yes, please submit."], False)],
    [(["Yes, go ahead and submit the registration."], False)],
    [(["Okay, thank you."], False)],
    [(["Uh-huh."], False)],
    [(["Great, go ahead."], False)],
    [(["Right, go ahead."], False)],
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
    "Wait.", "Go back.", "Right now", "Okay now", "Yes, send the other one.",
    "Yes, go ahead and cancel it.", "Yes, I mean no.", "Yes, tomorrow.", "No, thanks.", "Thanks.", "Yes, the other one.",
    "Okay, now wait.", "Of course not.", "Sure, after I check.", "Yeah right.", "Right.",
])
def test_anything_but_a_plain_yes_runs_nothing(ctrl, quick, answer):
    comp = wire(ctrl)
    asyncio.run(asked_then_heard(ctrl, [([answer], False)]))
    assert not resent(comp)


def test_words_begun_before_the_quiet_ends_count_however_late_their_transcript(ctrl, quick):
    # verify4: "Yes." 0.9 s "Actually, no, wait." submitted: the answer was decided on "Yes." alone.
    comp = wire(ctrl)

    async def main():
        await ctrl.act(SUBMIT)
        ctrl.on_state("speaking")
        await real_sleep(0.01)
        await say(ctrl, ["Yes."])
        await real_sleep(QUIET * 0.6)
        ctrl.on_voice(True, time.time())
        await real_sleep(QUIET * 2)  # still talking when the yes alone would have run
        ctrl.on_voice(False, time.time())
        ctrl.flushed_at = time.time()
        await real_sleep(LATE)
        ctrl.final_at = time.time()
        await ctrl.on_transcript("Actually, no, wait.", final=True)
        await real_sleep(QUIET + 0.1)
    asyncio.run(main())
    assert not resent(comp) and ctrl.pending is None


class Refusing(Computer):
    """Refuses the first resend with the ok_id, the user's mouse having moved after the question, and keeps it."""

    async def perform_rpc(self, destination_identity, method, payload, response_timeout):
        req = json.loads(payload)
        if "ok_id" in req and not any("ok_id" in p for p in self.payloads):
            self.payloads.append(req)
            return json.dumps({"status": "needs_ok", "ok_id": req["ok_id"], "ask": ASK, "timing": {}, "results": [
                "nothing ran: the user used the mouse or keyboard after being asked; ask them again",
                f"needs the user's OK: {ASK}"]})
        return await super().perform_rpc(destination_identity, method, payload, response_timeout)


def test_a_yes_the_computer_refuses_is_said_and_asked_again(ctrl, quick):
    # verify4: refused, Sky said "I'll go ahead and submit that for you" and nothing was submitted.
    comp = Refusing()
    wire(ctrl)
    ctrl.ctx.room.local_participant = comp

    async def main():
        await asked_then_heard(ctrl, [(["Yes, go ahead."], False)])
        told = ctrl.session.replies[-1]
        gemini = await ctrl.act(SUBMIT)  # Gemini heard the yes too
        ctrl.on_state("listening")
        ctrl.on_state("speaking")  # asks again
        await real_sleep(0.01)
        await say(ctrl, ["Yes."])
        await real_sleep(QUIET + 0.1)
        return told, gemini
    told, gemini = asyncio.run(main())
    first, second = resent(comp)
    assert told.startswith("The user said yes, but it did not run: nothing ran: the user used the mouse")
    assert "Should I" in told and "Should I" in gemini and second["ok_id"] == first["ok_id"] == "ab12cd34"
    assert ctrl.session.replies[-1].startswith("The user said yes, so this ran") and ctrl.pending is None


def test_a_hedge_drops_the_held_step(ctrl, quick):
    """Roy (12-21): anything but a plain yes drops the held step at once and is a new request; a later yes runs nothing."""
    comp = wire(ctrl)

    async def main():
        await asked_then_heard(ctrl, [(["Okay, hold on."], False)])
        dropped = ctrl.pending is None
        await say(ctrl, ["Yes."])
        await real_sleep(QUIET + 0.1)
        return dropped
    assert asyncio.run(main()) and resent(comp) == []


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
    assert not resent(comp) and ctrl.pending is None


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


def test_an_answer_not_taken_is_dropped_not_asked_again(ctrl, quick):
    # Was (verify5): asked again. Roy (12-21): it then would not do what he said next; now the step is dropped.
    comp = wire(ctrl)

    async def main():
        await asked_then_heard(ctrl, [(["Yes, after I check it."], False)])
        ctrl.on_state("speaking")
        ctrl.said = (ctrl.speaking_at, "Okay.")
        ctrl.on_state("listening")
        ctrl.state_at -= 0.6
        await real_sleep(0.2)
    asyncio.run(main())
    assert not resent(comp) and ctrl.pending is None
    assert not any('Should I click "Submit registration"' in r for r in ctrl.session.replies)


def test_gemini_asking_again_by_itself_is_not_doubled(ctrl, quick):
    wire(ctrl)

    async def main():
        await asked_then_heard(ctrl, [(["Yes, after I check it."], False)])
        ctrl.on_state("speaking")
        ctrl.said = (ctrl.speaking_at, "Sure. Should I submit it once you have checked?")
        ctrl.on_state("listening")
        ctrl.state_at -= 0.6
        await real_sleep(0.2)
    asyncio.run(main())
    assert not any("nothing ran" in r for r in ctrl.session.replies)


class Doer:
    busy, repeat = False, False

    async def run(self, goal, max_steps=None, repeat=False, context=""):
        return "done"


def test_gemini_resending_the_step_with_do_keeps_the_yes(ctrl, quick):
    # verify5: Gemini's do while the yes was being heard made a new hold and dropped the yes.
    comp = wire(ctrl)
    ctrl.fast = Doer()

    async def main():
        await ctrl.act(SUBMIT)
        before = await ctrl.do('Click "Submit registration"', False)
        ctrl.on_state("speaking")
        await real_sleep(0.01)
        await say(ctrl, ["Yes, submit."])
        during = await ctrl.do('Click "Submit registration"', False)
        await real_sleep(0.05)
        return before, during
    before, during = asyncio.run(main())
    assert "Should I" in before and during.startswith("It ran on the user's yes") and len(resent(comp)) == 1


def test_first_words_that_are_no_yes_drop_the_held_step_while_the_user_still_talks(ctrl, quick):
    # Roy (12-21): "No. No. No." and 14 s more talk; the question and its amber box stayed up, and nothing ran till he stopped.
    comp = wire(ctrl)

    async def main():
        await ctrl.act(SUBMIT)
        ctrl.on_state("speaking")
        await real_sleep(0.01)
        ctrl.on_voice(True, time.time())  # and goes on talking
        await real_sleep(0.01)
        ctrl.final_at = time.time()
        await ctrl.on_transcript("No. No. No.", final=True)
        await real_sleep(0.1)
        return ctrl.pending
    assert asyncio.run(main()) is None and not resent(comp)
    assert any(p.get("clear") == ["held", "held_label"] for p in comp.payloads)
