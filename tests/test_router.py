"""The fast path: the router's classes, the text brain running a sure class at once instead of asking Flash, and the
end-of-turn wrapper with the native model mocked."""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest

from sky import router, turn
from sky.protocol import RPC_STOP

from .test_text_brain import WAIT, lines, make, words  # noqa: F401  (make is a fixture)


def test_keys_named_by_the_words():
    assert [router.key(t) for t in ["Left.", "down", "Press end.", "Hit enter.", "Go left.", "Press the space bar."]] == \
        ["left", "down", "end", "enter", "left", "space"]
    assert [router.key(t) for t in ["Left. Down.", "Turn left at the light", "Dumb.", "Click enter the room"]] == [None] * 4


@pytest.mark.parametrize("said, kind", [
    ("Left.", "KEY"), ("Down.", "KEY"), ("Right.", "KEY"), ("Press end.", "KEY"), ("Press enter.", "KEY"),
    ("Click next.", "HOLO"), ("Click New Game.", "HOLO"), ("Close the window.", "HOLO"),
    ("Hey, Sam. Can you open the window? It's really hot in here.", "IGNORE"),
])
def test_the_trained_router_takes_what_flash_did_in_one_step(said, kind):
    assert router.Router()(said)[0::2] == (kind, True)


@pytest.mark.parametrize("said", ["Open Wikipedia and search for WebRTC.", "Fill in this form and submit it.",
                                  "Write it to Andrew.", "Can you hear me?", "Make the subject skydive.",
                                  "Play this game yourself.", "Click the blue button every time it appears.",
                                  "Left. Down.", "Okay. Stop drawing."])
def test_the_trained_router_leaves_the_rest_to_flash(said):
    assert not router.Router()(said)[2]


class Sure:
    """A router that is sure of what the table says and of nothing else."""

    def __init__(self, table: dict[str, str]) -> None:
        self.table, self.asked = table, []

    def __call__(self, text):
        self.asked.append(text)
        kind = self.table.get(text, "BRAIN")
        return kind, 0.99, kind != "BRAIN"


async def pause(c, at=None) -> None:
    """The user goes quiet and the end-of-turn model says they are done."""
    at = at or time.time()
    c.talking, c.quiet_at = False, at
    c.on_turn(True, 0.9, 20.0, at)


def flash_never_asked(model) -> bool:
    return not [w for w, _ in model.asked if w]


def test_a_key_runs_on_its_final_alone_and_flash_reads_it_in_the_timeline(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.brain.router = Sure({"Left.": "KEY"})

    async def main():
        await words(c, "Left.", True)
        await asyncio.sleep(0.05)
        await words(c, "What did you just do?", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert lines(comp) == [["press left"]]
    assert [w for w, _ in model.asked] == ["What did you just do?"]
    prompt = model.calls[-1][0]
    assert 'the user: "Left."' in prompt and 'you (the fast path, at once): act ["press left"] → ok' in prompt
    assert [r["run"] for r in log.kinds("router")] == [True, False] and "ms" in log.kinds("router")[0]


def test_an_utterance_runs_once_from_its_interim_and_its_final(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.brain.router = Sure({"Left.": "KEY", "Down.": "KEY"})

    async def main():
        await words(c, "Left.", False)
        await asyncio.sleep(0.02)
        await words(c, "Left.", False)
        await words(c, "Left. Down.", True)  # its final, with more words: only those are new
        await asyncio.sleep(0.05)
        c.on_turn(True, 0.9, 20.0, time.time())
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert lines(comp) == [["press left"], ["press down"]] and flash_never_asked(model)


def test_growing_interims_run_each_word_once(make):
    c, comp, model, log = make(lambda *a: WAIT)

    async def main():
        for text, final in [("Left.", False), ("Left. Left.", False), ("Left. Left. Down.", True)]:
            await words(c, text, final)
            await asyncio.sleep(0.02)
    asyncio.run(main())
    assert lines(comp) == [["press left"], ["press left"], ["press down"]]


def test_an_instant_command_after_a_routed_key_still_runs(make):
    c, comp, model, log = make(lambda *a: WAIT)

    async def main():
        await words(c, "Left.", False)
        await asyncio.sleep(0.02)
        await words(c, "Left. Scroll down.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert lines(comp) == [["press left"], ["scroll down 1"]]


def test_history_cannot_run_on_a_suffix_left_by_the_key_router(make):
    c, comp, model, log = make(lambda *a: WAIT)

    async def main():
        await words(c, "Left.", False)
        await asyncio.sleep(0.02)
        await words(c, "Left. Go forward.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert lines(comp) == [["press left"]]


def test_flash_goes_on_with_the_request_it_was_on_when_a_key_comes(make):
    def decide(heard, complete, prompt):
        if heard.startswith("Open Wikipedia"):
            return {"kind": "act", "lines": ["open wikipedia.org"]}
        typed = "WebRTC" in str(comp.acts)
        return {"kind": "act", "lines": ['type "WebRTC"', "press enter"]} if not heard and not typed else WAIT
    c, comp, model, log = make(decide)
    model.delay = lambda w: 0.2 if not w else 0.02

    async def main():
        await words(c, "Open Wikipedia and search for WebRTC.", True)
        await asyncio.sleep(0.1)  # the next step's decision is in flight
        await words(c, "Down.", True)
        await asyncio.sleep(0.4)
    asyncio.run(main())
    assert lines(comp)[:3] == [["open wikipedia.org"], ["press down"], ['type "WebRTC"', "press enter"]]


def test_a_failed_fast_step_is_in_the_timeline(make):
    c, comp, model, log = make(lambda *a: WAIT)

    async def gone(*a, **k):
        raise RuntimeError("computer gone")
    comp.perform_rpc = gone

    async def main():
        await words(c, "Left.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert log.kinds("brain_step_failed") and "failed: RuntimeError('computer gone')" in c.brain.timeline[-1][1]


@pytest.mark.parametrize("text", [
    "Open settings and choose sound", "Tap tools. Select brush.", "Close it then save",
    "Please send that", "Draft a memo", "Create a report", "Write a reply", "Open notes to type a list",
    'Say "click confirm"', "Click print twice", "The other one.", "Click send",
])
def test_confident_holo_still_needs_one_explicit_interface_step(make, text):
    c, comp, model, log = make(lambda *_: WAIT)
    c.brain.router = Sure({text: "HOLO"})

    async def main():
        await words(c, text, True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert not log.kinds("router")[0]["run"] and model.asked == [(text, True)]
    assert not c.fast.goals and not comp.acts


def test_holo_waits_for_the_end_of_the_turn_then_takes_the_users_words(make):
    c, comp, model, log = make(lambda *a: {"kind": "act", "lines": ['click "New Game"']})
    c.turn_detector = True
    c.brain.router = Sure({"Click new game.": "HOLO"})
    model.delay = 0.2

    async def main():
        await words(c, "Click new game.", True)  # no verdict yet: Flash starts on it as before
        await asyncio.sleep(0.05)
        await pause(c, c.final_at - 0.1)
        await asyncio.sleep(0.3)
    asyncio.run(main())
    assert c.fast.goals == ["Click new game."] and c.fast.max_steps == 1
    assert lines(comp) == []  # Flash's decision, in flight when the fast path took the words, is dropped
    assert log.kinds("do")[0]["goal"] == "Click new game."
    assert "Click new game." in c.fast.context  # "Click it." needs what came before (Roy, 12-21)


def test_holo_runs_from_the_final_that_comes_after_the_verdict(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.turn_detector = True
    c.brain.router = Sure({"Close the window.": "HOLO"})

    async def main():
        c.speech_onset = time.time() - 1
        await pause(c)
        await asyncio.sleep(0.01)
        await words(c, "Close the window.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert c.fast.goals == ["Close the window."] and flash_never_asked(model)


def test_a_verdict_from_before_the_last_words_does_not_count(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.turn_detector = True
    c.brain.router = Sure({"Close the window.": "HOLO"})

    async def main():
        await pause(c, time.time() - 1)
        c.speech_onset = time.time() - 0.5  # they spoke again since
        await words(c, "Close the window.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert c.fast.goals == [] and model.asked[0] == ("Close the window.", True)


def test_without_the_end_of_turn_model_holo_runs_from_its_final_once(make):
    """SKY_EOT off (12-21): no verdict ever came, so no one-step command took the fast path."""
    c, comp, model, log = make(lambda heard, *a: {"kind": "act", "lines": ['click "New Game"']} if heard else WAIT)
    c.turn_detector = False
    c.brain.router = Sure({"Click new game.": "HOLO"})

    async def main():
        await words(c, "Click new game.", False)  # its interim: the user may say more
        await asyncio.sleep(0.05)
        assert c.fast.goals == []
        await words(c, "Click new game.", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert c.fast.goals == ["Click new game."] and lines(comp) == []  # Flash's decision on the interim is dropped


def test_without_the_end_of_turn_model_an_answer_to_skys_question_goes_to_flash(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.turn_detector = False
    c.brain.router = Sure({"The first one.": "HOLO"})

    async def main():
        await c.brain.say("Which Andrew?")
        await words(c, "The first one.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert c.fast.goals == [] and model.asked[0] == ("The first one.", True)


def test_holo_without_the_executor_goes_to_flash(make):
    c, comp, model, log = make(lambda heard, *a: {"kind": "act", "lines": ['click "New Game"']} if heard else WAIT,
                               executor=False)
    c.brain.router = Sure({"Click new game.": "HOLO"})

    async def main():
        await pause(c)
        await words(c, "Click new game.", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert lines(comp) == [['click "New Game"']] and model.asked[0] == ("Click new game.", True)


def test_words_the_router_is_not_sure_of_go_to_flash_as_before(make):
    c, comp, model, log = make(lambda heard, *a: {"kind": "act", "lines": ["press left"]} if heard else WAIT)
    c.brain.router = lambda text: ("KEY", 0.4, False)

    async def main():
        await pause(c)
        await words(c, "Left.", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert model.asked[0] == ("Left.", True) and lines(comp) == [["press left"]]
    assert log.kinds("router")[0] == {**log.kinds("router")[0], "route": "KEY", "sure": False, "run": False}


def test_stop_and_ignore(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.brain.router = Sure({"Okay, stop drawing.": "STOP", "Hey Sam, open the window.": "IGNORE"})

    async def main():
        await pause(c)
        await words(c, "Okay, stop drawing.", True)
        await asyncio.sleep(0.05)
        c.speech_onset = time.time()
        await pause(c)
        await words(c, "Hey Sam, open the window.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert (RPC_STOP, "gemini stop") in comp.rpcs and flash_never_asked(model) and lines(comp) == []
    assert any('not for Sky, ignored: "Hey Sam, open the window."' in what for _, what in c.brain.timeline)


def test_an_answer_to_skys_question_goes_to_flash(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.brain.router = Sure({"The first one.": "HOLO"})

    async def main():
        await c.brain.say("Which Andrew?")
        await pause(c)
        await words(c, "The first one.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert c.fast.goals == [] and model.asked[0] == ("The first one.", True)


def test_a_sentence_still_being_said_is_not_routed(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.brain.router = Sure({"Left": "KEY"})

    async def main():
        await words(c, "Left", False)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert lines(comp) == [] and c.brain.router.asked == []


class Model:
    def __init__(self, p: float) -> None:
        self.p, self.calls = p, []

    def predict(self, pcm, turn_samples=None):
        self.calls.append((len(pcm), turn_samples))
        return self.p


def frames(detector, seconds: float, loud: bool) -> None:
    for _ in range(round(seconds * 100)):
        detector.push(np.full(160, 3000 if loud else 0, np.int16), loud)


def test_the_turn_detector_sends_the_turns_last_two_seconds_and_its_length():
    d = turn.TurnDetector(Model(0.9))
    frames(d, 0.5, False)  # quiet before anyone spoke is no turn
    frames(d, 2.5, True)
    frames(d, 0.1, False)
    ended, p, ms = asyncio.run(d.check())
    assert (ended, p) == (True, 0.9) and d.model.calls == [(32000, 41600)]
    frames(d, 0.3, False)
    assert d.samples == 0  # the turn ended: quiet after it opens none


def test_an_unsure_pause_keeps_the_turn_open_until_a_long_quiet():
    d = turn.TurnDetector(Model(0.1))
    frames(d, 1.0, True)
    frames(d, 0.1, False)
    assert asyncio.run(d.check())[0] is False
    frames(d, 0.5, True)
    asyncio.run(d.check())
    assert d.model.calls[-1] == (25600, 25600)
    frames(d, turn.QUIET_ENDS_S + 0.1, False)
    frames(d, 0.2, True)
    assert d.samples == 3200
