"""The text brain without a model or a room: scripted transcripts, a scripted decision model, a fake computer
and executor. It acts on words still being spoken, replaces a goal the rest of the sentence changed, ignores
speech not meant for Sky, and leaves the yes for a held step to the Controller."""

from __future__ import annotations

import asyncio
import json
import re
import time
from types import SimpleNamespace

import pytest

from sky import agent, marks, text_brain
from sky.protocol import RPC_ACT, RPC_ELEMENTS, RPC_HOLD, RPC_SHOW, RPC_STOP

ASK = 'click "Submit registration" (a submit button)'
SUBMIT = 'click "Submit registration"'


class Log(list):
    def __call__(self, kind, **kw):
        self.append((kind, kw))

    def kinds(self, kind):
        return [kw for k, kw in self if k == kind]


class Computer:
    """computer.act: needs_ok for SUBMIT without an ok_id, ok for the rest. Also the room's text streams."""

    def __init__(self, delay: float = 0.0) -> None:
        self.acts, self.rpcs, self.lines, self.user, self.styles = [], [], [], [], []
        self.listed = ""  # the element list computer.elements answers
        self.delay = delay

    async def perform_rpc(self, destination_identity, method, payload, response_timeout):
        self.rpcs.append((method, payload))
        if method == RPC_ELEMENTS:
            return self.listed
        if method == RPC_SHOW:
            req = json.loads(payload)
            return json.dumps({"shown": [f'{i.get("id", "m1")} {i["type"]}' for i in req["items"]],
                               "cleared": req["clear"], "errors": []})
        if method != RPC_ACT:
            return ""
        req = json.loads(payload)
        self.acts.append(req)
        await asyncio.sleep(self.delay)
        if SUBMIT in req["lines"] and "ok_id" not in req:
            return json.dumps({"status": "needs_ok", "ok_id": "ok1", "ask": ASK,
                               "results": [f"needs the user's OK: {ASK}"], "timing": {}})
        return json.dumps({"status": "ok", "results": ["done"], "timing": {}})

    async def send_text(self, text, topic, attributes):
        self.lines.append(text)
        self.styles.append(json.loads(attributes.get("sky.style", "null")))

    async def stream_text(self, topic, sender_identity, attributes):
        user = self.user

        class Writer:
            async def write(self, text):
                user.append((attributes["lk.segment_id"], attributes["lk.transcription_final"], text))

            async def aclose(self):
                pass
        return Writer()


class Executor:
    def __init__(self) -> None:
        self.goals, self.goal, self.repeat, self.paused, self.current = [], "", False, False, None

    @property
    def busy(self) -> bool:
        return self.current is not None and not self.current.is_set()

    def stop(self) -> None:
        if self.current:
            self.current.set()

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def retarget(self, goal) -> None:
        self.goal = goal

    async def run(self, goal, max_steps=None, repeat=False, context="") -> str:
        self.stop()
        self.goals.append(goal)
        self.max_steps = max_steps
        self.context = context
        self.goal, self.repeat, self.paused = goal, repeat, False
        self.current = done = asyncio.Event()
        await done.wait()
        return "stopped: a new goal or the user interrupted"


class Model:
    """decide(words, complete, prompt) -> decision; records what it was asked."""

    def __init__(self, decide, delay: float = 0.02) -> None:
        self.decide, self.delay, self.asked, self.calls = decide, delay, [], []

    async def __call__(self, prompt, jpeg=None):
        m = re.search(r'The user, (done|still) speaking: "(.*)"', prompt)
        words, complete = (m[2], m[1] == "done") if m else ("", True)
        self.asked.append((words, complete))
        self.calls.append((prompt, jpeg))
        await asyncio.sleep(self.delay(words) if callable(self.delay) else self.delay)
        return self.decide(words, complete, prompt)


WAIT = {"kind": "wait"}


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr(text_brain, "DEBOUNCE_S", 0.05)
    monkeypatch.setattr(agent, "ANSWER_QUIET_S", 0.05)
    monkeypatch.setattr(agent, "MID_ASK_S", 0.05)
    monkeypatch.setattr(agent, "FINAL_WAIT_S", 0.3)
    monkeypatch.setattr(agent, "HOLD_QUIET_S", 0.02)

    def make(decide, executor: bool = True, delay: float = 0.0):
        log = Log()
        c = text_brain.TextController(None, log, None)
        comp = Computer(delay)
        c.ctx = SimpleNamespace(room=SimpleNamespace(local_participant=comp))
        c.pump = SimpleNamespace(last_act=0.0, latest=None, latest_capture=float("inf"))
        c.fast = Executor() if executor else None
        model = Model(decide)
        c.brain = c.session = text_brain.TextBrain(c, model, "user")
        return c, comp, model, log
    return make


async def words(c, text: str, final: bool) -> None:
    """A transcript: an interim while the user talks, a final once they went quiet."""
    now = time.time()
    if final:
        c.final_at = now
        if c.talking:
            c.talking, c.quiet_at = False, now
    else:
        c.interim_at, c.talking = now, True
    await c.on_transcript(text, final)


async def breath(c, finals: list[str]) -> None:
    """The user says something and goes quiet; Deepgram's finals come."""
    c.on_voice(True, time.time())
    await asyncio.sleep(0.01)
    c.on_voice(False, time.time())
    c.flushed_at = time.time()
    for text in finals:
        await words(c, text, True)


def lines(comp) -> list[list[str]]:
    return [a["lines"] for a in comp.acts]


def test_name_autocomplete_distinguishes_matching_names_from_other_suggestions():
    for executor in (True, False):
        rules = text_brain.system(executor, False)
        assert "Inspect the refreshed suggestions" in rules
        assert "click the sole matching name or address immediately" in rules
        assert "Only if multiple options match the same spoken name, ask which" in rules


@pytest.mark.parametrize("command", ["back", "forward"])
def test_history_needs_the_whole_turn(make, command):
    c, comp, model, log = make(lambda *_: WAIT)
    phrase = f"Go {command}."

    async def main():
        await words(c, phrase, False)
        await asyncio.sleep(0.04)
        await words(c, f"Go {command} to the heading.", True)
        await asyncio.sleep(0.08)
        await breath(c, ["Actually,", phrase])
        await asyncio.sleep(0.08)
        await breath(c, [phrase, "to the heading."])
        await asyncio.sleep(0.08)
        assert not comp.acts
        await breath(c, [phrase])
        await asyncio.sleep(0.06)
    asyncio.run(main())
    assert lines(comp) == [[command]] and comp.acts[0]["source"] == "instant"
    assert (f"{phrase} to the heading.", True) in model.asked


@pytest.mark.parametrize("final_first", [True, False])
def test_history_waits_for_both_end_of_turn_and_final(make, final_first):
    c, comp, model, log = make(lambda *_: WAIT)
    c.turn_detector = True

    async def main():
        c.on_voice(True, time.time())
        c.on_voice(False, time.time())
        if final_first:
            await words(c, "Forward.", True)
        else:
            c.on_turn(True, 0.9, 10, c.quiet_at)
        await asyncio.sleep(0.05)
        assert not comp.acts
        if final_first:
            c.on_turn(True, 0.9, 10, c.quiet_at)
        else:
            await words(c, "Forward.", True)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert lines(comp) == [["forward"]] and not c.brain.turn


def test_history_does_not_run_on_the_tail_of_an_interrupted_turn(make):
    c, comp, model, log = make(lambda *_: WAIT)

    async def main():
        c.last_act_at = time.time()
        await breath(c, ["No.", "Go back."])
        await asyncio.sleep(0.06)
    asyncio.run(main())
    assert not comp.acts and not log.kinds("instant")


def test_acts_on_words_still_being_spoken(make):
    def decide(heard, complete, prompt):
        if not complete and heard.startswith("Open Wikipedia and"):
            return {"kind": "act", "lines": ["open wikipedia.org"]}
        if complete:
            return {"kind": "do", "goal": 'Open wikipedia.org, type "WebRTC" into "Search Wikipedia" and press enter'}
        return WAIT
    c, comp, model, log = make(decide)

    async def main():
        await words(c, "Open", False)
        await asyncio.sleep(0.1)
        await words(c, "Open Wikipedia and", False)
        await asyncio.sleep(0.15)
        before_final = lines(comp)
        await words(c, "Open Wikipedia and search for WebRTC.", True)
        await asyncio.sleep(0.15)
        return before_final
    assert asyncio.run(main()) == [["open wikipedia.org"]]
    assert c.fast.goals == ['Open wikipedia.org, type "WebRTC" into "Search Wikipedia" and press enter']
    assert log.kinds("do") and lines(comp) == [["open wikipedia.org"]]


@pytest.mark.parametrize("step, role, first", [(['click "Search"', 'type "{}"'], "combobox", ['click "Search"']),
                                               (['type "{}" into #3'], "field", ["click #3"]),
                                               (['click #3', 'type "{}"'], "button", None)])
def test_typing_waits_for_the_last_words_and_only_a_field_is_clicked_meanwhile(make, step, role, first):
    def decide(heard, complete, prompt):
        return {"kind": "act", "lines": [line.format(heard.split()[-1]) for line in step]} if heard else WAIT
    c, comp, model, log = make(decide, executor=False)
    comp.listed = f'#3 {role} "Search" 500,40'

    async def main():
        await words(c, "Search for Web", False)
        await asyncio.sleep(0.15)
        early = lines(comp)
        await words(c, "Search for WebRTC", True)
        await asyncio.sleep(0.15)
        return early
    assert asyncio.run(main()) == ([first] if first else [])  # a button may submit: "Search" alone searched for nothing
    assert lines(comp)[-1] == [line.format("WebRTC") for line in step]


def test_interims_are_throttled_and_the_same_words_not_decided_twice(make):
    c, comp, model, log = make(lambda *a: WAIT)

    async def main():
        await words(c, "Open", False)
        await asyncio.sleep(0.01)
        first = len(model.asked)  # the first words of a turn are decided on at once
        for i in range(10):
            await words(c, "Open the " + "very " * i, False)
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        n = len(model.asked)
        for _ in range(5):
            await words(c, "Open the " + "very " * 9, False)
            await asyncio.sleep(0.06)
        return first, n
    first, n = asyncio.run(main())
    assert first == 1 and 2 <= n <= 4 and len(model.asked) == n


@pytest.mark.parametrize("same", [False, True])
def test_the_rest_of_the_sentence_replaces_the_goal_once(make, same):
    first = 'Open wikipedia.org, type "WebRTC" into "Search Wikipedia" and press enter'
    then = first if same else first + ', then click "History"'

    def decide(heard, complete, prompt):
        if "history" in heard:
            return {"kind": "do", "goal": then}
        return {"kind": "do", "goal": first} if "WebRTC" in heard else WAIT
    c, comp, model, log = make(decide)

    async def main():
        await words(c, "Open Wikipedia and search for WebRTC", True)
        await asyncio.sleep(0.1)
        c.fast.pause()  # the Controller pauses it while the user goes on
        await words(c, "and show me its history.", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert c.fast.goals == ([first] if same else [first, then]) and not c.fast.paused
    assert bool(log.kinds("brain_repeat")) == same


def test_a_do_never_starts_on_words_still_being_spoken(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "do", "goal": f"Search Wikipedia for {heard[11:]}"})

    async def main():
        await words(c, "Search for Rasp", False)
        await asyncio.sleep(0.15)
        early = list(c.fast.goals)
        await words(c, "Search for Raspberry Pi.", True)
        await asyncio.sleep(0.1)
        return early
    assert asyncio.run(main()) == [] and c.fast.goals == ["Search Wikipedia for Raspberry Pi."]


def test_an_act_that_did_not_run_may_be_tried_again(make):
    tries = []

    async def flaky(**kw):
        if kw["method"] != "computer.act":  # the element list each result carries
            return "[]"
        tries.append(kw)
        if len(tries) == 1:
            return json.dumps({"status": "error", "results": ['no "Search" on screen'], "timing": {}})
        return json.dumps({"status": "ok", "results": ["clicked"], "timing": {}})
    c, comp, model, log = make(lambda heard, complete, p: WAIT if "→ ok" in p else {"kind": "act", "lines": ['click "Search"']},
                               executor=False)
    comp.perform_rpc = flaky

    async def main():
        await words(c, "Click search.", True)
        await asyncio.sleep(0.2)
    asyncio.run(main())
    assert len(tries) == 2 and not log.kinds("brain_repeat")


def test_an_act_that_failed_twice_is_not_sent_again_until_the_user_speaks(make):
    """Roy (12-21): the same refused click sent 12 times in 13 s."""
    async def refused(**kw):
        if kw["method"] != "computer.act":
            return "[]"
        comp.acts.append(json.loads(kw["payload"]))
        return json.dumps({"status": "error", "results": ['nothing clicked: #5 is no longer there'], "timing": {}})
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": ["click #5"]}, executor=False)
    comp.perform_rpc = refused

    async def main():
        await words(c, "Open the calendar tab.", True)
        await asyncio.sleep(0.4)
        before = len(comp.acts)
        await breath(c, ["Open the calendar tab."])  # the user speaks again: it may be tried once more
        await asyncio.sleep(0.4)
        return before
    assert asyncio.run(main()) == 2 and len(comp.acts) == 3
    assert any("not sent again: it failed twice" in what for _, what in c.brain.timeline)
    assert len(model.asked) < 8  # told once, not asked again after each refusal


def test_after_hold_on_a_step_from_before_waits_for_more_words(make):
    old, new = "Search Wikipedia for WebRTC", "Search Wikipedia for Raspberry Pi"

    def decide(heard, complete, prompt):
        if "Raspberry" in heard:
            return {"kind": "do", "goal": new}
        if "No, wait" in heard:
            return WAIT
        return {"kind": "do", "goal": old} if "WebRTC" in heard else {"kind": "act", "lines": ["open wikipedia.org"]}
    c, comp, model, log = make(decide, delay=0.3)

    async def main():
        await words(c, "Open Wikipedia and", False)
        await asyncio.sleep(0.1)  # the open runs
        await words(c, "Open Wikipedia and search for WebRTC.", True)
        await asyncio.sleep(0.05)  # its do waits for the open
        c.on_voice(True, time.time())  # held: the open runs
        await asyncio.sleep(0.01)
        c.on_voice(False, time.time())
        c.flushed_at = time.time()
        await words(c, "No, wait.", True)
        await asyncio.sleep(0.4)
        before = list(c.fast.goals)
        await breath(c, ["Search for Raspberry Pi instead."])
        await asyncio.sleep(0.2)
        return before
    assert asyncio.run(main()) == [] and c.fast.goals == [new]


def test_a_failed_decision_is_tried_once_more_then_the_user_is_told(make):
    c, comp, model, log = make(lambda *a: WAIT)
    fails = []

    async def broken(prompt, jpeg=None):
        fails.append(prompt)
        raise RuntimeError("503")
    c.brain.model = broken

    async def main():
        await words(c, "Open Wikipedia.", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert len(fails) == 2 and comp.lines == ["Sorry, that did not get through. Please say it again."]
    assert c.brain.judged == 1 and not c.brain.turn


def test_a_step_that_raises_leaves_the_next_one_running(make):
    calls = []

    async def gone(**kw):
        if kw["method"] != RPC_ACT:  # the element list each decision reads
            return ""
        calls.append(kw)
        if len(calls) == 1:
            raise ConnectionError("computer left the room")
        return json.dumps({"status": "ok", "results": ["done"], "timing": {}})
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": [f"open {heard.split()[1]}"]}
                               if complete and heard else WAIT, executor=False)
    comp.perform_rpc = gone

    async def main():
        await words(c, "Open wikipedia.org", True)
        await asyncio.sleep(0.1)
        await words(c, "Open youtube.com", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert log.kinds("brain_step_failed") and json.loads(calls[1]["payload"])["lines"] == ["open youtube.com"]


def test_an_interim_whose_final_never_came_is_dropped(make, monkeypatch):
    c, comp, model, log = make(lambda *a: WAIT)
    monkeypatch.setattr(agent, "FINAL_WAIT_S", 0.2)

    async def main():
        c.on_voice(True, time.time())
        await words(c, "Uh", False)
        c.on_voice(False, time.time())
        await asyncio.sleep(0.3)
        c.brain._start("note")
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert model.asked == [("Uh", False), ("", True)]


def test_a_step_decided_before_a_takeover_is_dropped(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": ['click "Search"']}, delay=0.3)

    async def main():
        await words(c, "Open Wikipedia.", True)  # its act is slow, the next step waits behind it
        await asyncio.sleep(0.05)
        await words(c, "Click search.", True)
        await asyncio.sleep(0.05)
        c.take_over()
        await asyncio.sleep(0.05)
        c.held_at = 0.0  # the user spoke again
        await asyncio.sleep(0.4)
    asyncio.run(main())
    assert log.kinds("brain_dropped")


def test_a_correction_runs_once_the_computer_is_free(make):
    new = 'Type "Raspberry Pi" into "Search Wikipedia" and press enter'
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "do", "goal": new} if "Raspberry" in heard else WAIT)

    async def main():
        c.fast.goal, c.fast.current = "Open wikipedia.org and search for WebRTC", asyncio.Event()
        c.last_act_at = time.time()
        c.on_voice(True, time.time())  # the executor works: the computer is held while the user talks
        await asyncio.sleep(0.01)
        held = bool(c.hearing)
        c.on_voice(False, time.time())
        c.flushed_at = time.time()
        await words(c, "No, wait. Search for Raspberry Pi instead.", True)
        await asyncio.sleep(0.2)
        return held
    assert asyncio.run(main())
    assert c.fast.goals == [new]
    order = [k for k, _ in log if k in ("hold_kept", "do")]
    assert order == ["hold_kept", "do"]  # "No, wait." keeps the computer held until the new goal takes it
    assert [p for m, p in comp.rpcs if m == RPC_HOLD] == ["on", "off"] and not c.waiting


def test_a_step_for_words_the_user_since_corrected_never_starts(make):
    old, new = "Search Wikipedia for WebRTC", "Search Wikipedia for Raspberry Pi"

    def decide(heard, complete, prompt):
        if "Raspberry" in heard:
            return {"kind": "do", "goal": new}
        if "WebRTC" in heard:
            return {"kind": "do", "goal": old}
        return {"kind": "act", "lines": ["open wikipedia.org"]} if "Wikipedia" in heard else WAIT
    c, comp, model, log = make(decide, delay=0.3)  # the open loads slowly
    model.delay = lambda heard: 0.25 if "Raspberry" in heard else 0.02

    async def main():
        await words(c, "Open Wikipedia and", False)
        await asyncio.sleep(0.1)  # the open runs
        await words(c, "Open Wikipedia and search for WebRTC.", True)
        await asyncio.sleep(0.05)  # its do waits for the open
        await words(c, "No, wait.", True)
        await words(c, "Search for Raspberry Pi instead.", True)
        await asyncio.sleep(0.4)
    asyncio.run(main())
    assert lines(comp) == [["open wikipedia.org"]] and c.fast.goals == [new]


def test_speech_not_for_sky_runs_nothing_and_the_paused_goal_goes_on(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "ignore"} if complete else WAIT)

    async def main():
        run = asyncio.create_task(c.fast.run("Open wikipedia.org and search for WebRTC"))
        await asyncio.sleep(0.01)
        c.last_act_at = time.time()
        await asyncio.sleep(0.01)
        c.speech_onset = time.time()
        await words(c, "Hey Sam, can you open the window?", False)
        paused = c.fast.paused
        await asyncio.sleep(0.1)
        await words(c, "Hey Sam, can you open the window? It's hot in here.", True)
        await asyncio.sleep(0.15)
        c.fast.stop()
        await run
        return paused
    assert asyncio.run(main())
    assert not c.fast.paused and comp.acts == [] and comp.lines == []
    assert any("not for Sky" in what for _, what in c.brain.timeline)


def held_step(c, comp, answer: str, bad_model_acts: bool = True):
    async def main():
        await breath(c, ["Fill in this form and submit it."])
        await asyncio.sleep(0.15)
        asked = list(comp.lines)
        await breath(c, [answer])
        await asyncio.sleep(0.3)
        return asked
    return asyncio.run(main())


@pytest.mark.parametrize("answer, runs", [("Yes, go ahead.", True), ("No, not yet.", False)])
def test_the_controller_decides_the_answer_to_its_question(make, answer, runs):
    def decide(heard, complete, prompt):
        if "Fill in" in heard or "Yes" in heard:  # a model that would act on the yes itself
            return {"kind": "act", "lines": [SUBMIT]}
        return WAIT
    c, comp, model, log = make(decide, executor=False)
    asked = held_step(c, comp, answer)
    assert asked == [f"Should I {ASK}?"]
    assert len([a for a in comp.acts if a.get("ok_id")]) == runs
    assert lines(comp).count([SUBMIT]) == 1 + runs  # the held try, and the yes's resend
    assert ("Yes, go ahead.", True) not in model.asked
    assert log.kinds("say_assistant") == [{"text": f"Should I {ASK}?"}]
    if not runs:  # a plain no ends it: the question is not asked again at once (verify8)
        assert ("No, not yet.", True) not in model.asked and c.pending is None and comp.lines == [f"Should I {ASK}?"]


def test_a_line_shows_on_the_page_in_the_harness_order(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "say", "text": "It is WebRTC's history."}
                               if complete else WAIT)

    async def main():
        await breath(c, ["What is this page about?"])
        await asyncio.sleep(0.1)
    asyncio.run(main())
    order = [k for k, kw in log if k in ("agent_state", "say_assistant")]
    assert order == ["agent_state", "say_assistant", "agent_state"] and comp.lines == ["It is WebRTC's history."]
    assert c.state == "listening" and c.said[1] == "It is WebRTC's history."
    assert [(f, t) for _, f, t in comp.user] == [("true", "What is this page about?")]


def test_final_objection_interrupts_repeat_and_retires_a_late_result(make):
    c, comp, model, log = make(lambda heard, *_: {"kind": "act", "lines": ["press tab" if heard else SUBMIT]})

    async def main():
        await c.do("keep sorting cards", True)
        await asyncio.sleep(0.01)
        c.brain._start("result")
        await asyncio.sleep(0)
        await words(c, "No.", False)
        c.on_turn(True, 0.9, 10, time.time())
        assert c.fast.busy and not c.paused
        await words(c, "No! Nope.", True)
        await asyncio.sleep(0.05)
        assert c.paused and not c.fast.busy and log.kinds("stop")
        assert not comp.acts and not comp.lines and model.asked == [("", True)]
        await breath(c, ["Move to the next field"])
        await asyncio.sleep(0.1)
        assert lines(comp) == [["press tab"]]
    asyncio.run(main())


@pytest.mark.parametrize("text", ["No, use the other one", 'Type "no"', "No."])
def test_corrections_dictation_and_idle_negatives_still_reach_flash(make, text):
    c, _, model, _ = make(lambda *_: WAIT)
    if text != "No.":
        c.last_act_at = time.time()

    async def main():
        await breath(c, [text])
        await asyncio.sleep(0.05)
        assert model.asked == [(text, True)] and not c.paused
    asyncio.run(main())


def test_a_stop_drops_what_was_about_to_run(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": ["open wikipedia.org"]}
                               if complete and "Wikipedia" in heard else WAIT)
    model.delay = 0.1

    async def main():
        await words(c, "Open Wikipedia.", True)
        await asyncio.sleep(0.02)
        await words(c, "Stop.", True)
        await asyncio.sleep(0.2)
    asyncio.run(main())
    assert comp.acts == [] and (RPC_STOP, "spoken stop") in comp.rpcs
    assert [kw["heard"] for kw in log.kinds("brain_decision")] == ["Open Wikipedia."]


def test_instant_phrases_never_reach_the_model(make):
    c, comp, model, log = make(lambda *a: {"kind": "act", "lines": ["scroll down 1"]})

    async def main():
        await words(c, "Scroll down", False)
        await asyncio.sleep(0.1)
        await words(c, "Scroll down.", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert model.asked == [] and lines(comp) == [["scroll down 1"]]  # the instant route's own


def test_steps_go_on_until_the_screen_shows_it_done(make, monkeypatch):
    monkeypatch.setattr(text_brain, "CONTINUES", 2)
    steps = [["open wikipedia.org"], ['click "Search Wikipedia"'], ['type "WebRTC"'], ["press enter"]]

    def decide(heard, complete, prompt):
        done = prompt.count("you: act ")
        return {"kind": "act", "lines": steps[done]} if done < len(steps) else WAIT
    c, comp, model, log = make(decide, executor=False)

    async def main():
        await words(c, "Search Wikipedia for WebRTC.", True)
        await asyncio.sleep(0.4)
    asyncio.run(main())
    assert lines(comp) == steps[:3] and log.kinds("brain_rests")  # the third look on results alone is one too many


@pytest.mark.parametrize("early, final_since, held", [(True, False, False), (True, True, True), (False, False, True)])
def test_only_more_words_of_a_sentence_a_step_started_from_take_no_hold(make, early, final_since, held):
    """A breath inside the sentence keeps its first step running; after its final, a "No, wait" or "Stop" is held."""
    c, comp, model, log = make(lambda *a: WAIT)

    async def main():
        c.acting = True  # the request's first step runs
        c.brain.early, c.interim_at = early, time.time() - 0.3
        c.final_at = time.time() - (0.1 if final_since else 1.0)
        c.on_voice(True, time.time())
        await asyncio.sleep(0.01)
        return bool(c.hearing)
    assert asyncio.run(main()) == held
    assert [p for m, p in comp.rpcs if m == RPC_HOLD] == (["on"] if held else [])


class Client:
    """genai.Client's aio.models: 404 for the names in missing, a 400 about thinking while the budget is set."""

    def __init__(self, missing=(), no_budget=False, served=("gemini-2.5-flash", "gemini-2.5-flash-lite"), refuse=()):
        self.calls = []

        async def generate_content(model, contents, config):
            self.calls.append(model)
            if model in refuse:
                raise text_brain.errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                                                     "message": "Request contains an invalid argument."}})
            if model in missing:
                raise text_brain.errors.ClientError(404, {"error": {"code": 404, "message": f"{model} is not found",
                                                                     "status": "NOT_FOUND"}})
            if no_budget and config.thinking_config and config.thinking_config.thinking_budget is not None:
                raise text_brain.errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                                                     "message": "thinking_budget is not supported"}})
            return SimpleNamespace(text='{"kind": "wait"}', usage_metadata=None)

        async def models_list():
            async def pager():
                for name in served:
                    yield SimpleNamespace(name="models/" + name, supported_actions=["generateContent"])
            return pager()
        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content, list=models_list))


@pytest.mark.parametrize("env", [None, "gemini-9-flash"])
def test_a_model_name_not_served_falls_back_and_logs_the_served_ones(monkeypatch, env):
    if env:
        monkeypatch.setenv("SKY_TEXT_MODEL", env)
    else:
        monkeypatch.delenv("SKY_TEXT_MODEL", raising=False)
    client = Client(missing={env, *text_brain.FLASH[:2]})
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: client)
    log = Log()
    flash = text_brain.Flash(log, executor=True)
    assert asyncio.run(flash("hello"))["kind"] == "wait"
    assert flash.names[0] == "gemini-2.5-flash-lite"
    assert log.kinds("text_model_list") == [{"missing": env or text_brain.FLASH[0],
                                             "served": ["gemini-2.5-flash", "gemini-2.5-flash-lite"]}]


def test_none_of_the_names_served_takes_the_newest_lite_flash(monkeypatch):
    monkeypatch.delenv("SKY_TEXT_MODEL", raising=False)
    client = Client(missing=set(text_brain.FLASH),
                    served=("gemini-2.0-flash", "gemini-9-flash-live", "gemini-9-flash", "gemini-9-flash-lite", "gemini-9-pro"))
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: client)
    flash = text_brain.Flash(Log(), executor=True)
    assert asyncio.run(flash("hello"))["kind"] == "wait"
    assert flash.names == ["gemini-9-flash-lite", "gemini-9-flash", "gemini-2.0-flash"]


def test_thinking_off_by_level_when_the_budget_is_refused(monkeypatch):
    client = Client(no_budget=True)
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: client)
    log = Log()
    flash = text_brain.Flash(log, executor=True)
    assert asyncio.run(flash("hello"))["kind"] == "wait"
    assert flash.config_of["gemini-2.5-flash"][0].thinking_level == text_brain.types.ThinkingLevel.MINIMAL
    calls = len(client.calls)
    asyncio.run(flash("hello"))
    assert len(client.calls) == calls + 1 and log.kinds("text_model_config")  # the setting that worked, at once


def test_names_that_all_answer_not_found_end_in_an_error_not_a_loop(monkeypatch):
    monkeypatch.delenv("SKY_TEXT_MODEL", raising=False)
    client = Client(missing={*text_brain.FLASH, "gemini-9-flash"}, served=("gemini-9-flash",))
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: client)
    with pytest.raises(RuntimeError):
        asyncio.run(text_brain.Flash(Log(), executor=True)("hello"))


def test_start_puts_the_brain_in_the_sessions_place_and_warms_the_model(monkeypatch):
    monkeypatch.delenv("SKY_TEXT_MODEL", raising=False)
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: Client(missing={text_brain.FLASH[0]}))
    log = Log()
    c = text_brain.TextController(None, log, None)

    async def main():
        await text_brain.start(c, "user")
        await asyncio.sleep(0.05)
    asyncio.run(main())
    assert c.session is c.brain and isinstance(c.brain, text_brain.TextBrain)
    assert [kw["model"] for kw in log.kinds("text_model_ready")] == ["gemini-2.5-flash-lite"]


@pytest.mark.parametrize("desktop", [False, True])
@pytest.mark.parametrize("executor", [False, True])
def test_flash_asks_before_editing_an_unspecified_value(desktop, executor):
    rules = text_brain.system(executor, desktop)
    assert 'ask for that value with "say" before editing it' in rules
    assert "Never guess or try a value while waiting" in rules


def test_delegate_requires_a_deliverable_and_continuous_operation_uses_executor(make):
    for executor in (True, False):
        rules = text_brain.system(executor, False)
        assert "Only delegate when the user asks for a deliverable" in rules
        assert ('use "do" with "until_stopped": true' in rules) == executor

    goal = "Keep sorting these cards as fast as possible"
    task = "Build a script to sort these cards"
    c, _, _, _ = make(lambda heard, *_: {"kind": "do", "goal": goal, "until_stopped": True}
                      if heard == goal else {"kind": "delegate", "task": task})
    builds = []
    c.hand_off = builds.append

    async def main():
        await breath(c, [goal])
        await asyncio.sleep(0.1)
        assert c.fast.goals == [goal] and c.fast.repeat and not builds
        await breath(c, [task])
        await asyncio.sleep(0.1)
        assert builds == [task] and c.fast.goals == [goal]
    asyncio.run(main())


def test_without_the_executor_the_model_is_not_offered_do():
    assert "do" not in text_brain.schema(False)["properties"]["kind"]["enum"]
    assert "do" in text_brain.schema(True)["properties"]["kind"]["enum"]


@pytest.mark.parametrize("acted, wrote", [(False, False), (True, False), (False, True)])
def test_the_ignore_task_fails_on_any_action_or_line_before_the_real_request(monkeypatch, acted, wrote):
    from tests import run_task as rt
    monkeypatch.setattr(rt, "audible_offset", lambda text: 0.0)
    client = [e for i, (start, end) in enumerate(((0, 9), (11, 14), (17, 19)))
              for e in ({"kind": "say", "text": f"u{i}", "ts": start}, {"kind": "speech_start", "ts": start},
                        {"kind": "speech_end", "ts": end})]
    client.append({"kind": "action", "cmd_id": "c", "line": "open wikipedia.org", "start": 12 if acted else 20,
                   "end": 21, "ts": 21})
    agent_log = [{"kind": "say_assistant", "text": "Sure.", "ts": 15 if wrote else 30}]
    state = {"url": "https://en.wikipedia.org/wiki/Raspberry_Pi", "scroll_y": 0, "submitted": False, "fields": {}}
    v = rt.judge("tignore", "t-x", state, sorted(client, key=lambda e: e["ts"]), agent_log, [], 0, 30)
    assert [b["ok"] for b in v["bars"]] == [not acted, not wrote, True]


@pytest.mark.parametrize("controls, path", [("fresh", "list"), ("empty", "image"), ("late", "timeout_image")])
def test_only_fresh_interims_skip_the_image(make, monkeypatch, controls, path):
    monkeypatch.setattr(text_brain.images, "encode", lambda *_: b"screen")
    c, comp, model, log = make(lambda *a: WAIT)
    c.pump.latest, c.pump.latest_capture = object(), 1.0
    c.listed = '#1 field "old"'
    if controls == "fresh":
        comp.listed = '#1 field "Name"'
    if controls == "late":
        monkeypatch.setattr(text_brain, "LIST_S", 0.005)
        c.elements = lambda: asyncio.sleep(1)

    async def main():
        await words(c, "Find the", False)
        await asyncio.sleep(0.06)
        await words(c, "Find the address", True)
        await asyncio.sleep(0.06)
        c.brain._start("result")
        await asyncio.sleep(0.06)
    asyncio.run(main())
    assert log.kinds("brain_decision")[0]["path"] == path
    assert [image for _, image in model.calls] == [None if controls == "fresh" else b"screen", b"screen", b"screen"]


@pytest.mark.parametrize("redirect", [False, True])
def test_interim_look_only_for_current_words_and_no_ambiguous_field(make, monkeypatch, redirect):
    monkeypatch.setattr(text_brain.images, "encode", lambda *_: b"screen")
    c, comp, model, log = make(lambda w, done, p: WAIT if done else {"kind": "look"} if "The screenshot:" not in p
                               else {"kind": "act", "lines": ['click "Name"']})
    c.pump.latest, c.pump.latest_capture = object(), 1.0
    comp.listed = '#1 field "Name"\n#2 field "Name"'

    async def main():
        await words(c, "Fill in", False)
        await asyncio.sleep(0.01)
        if redirect:
            await words(c, "Never mind", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert not comp.acts
    assert log.kinds("brain_decision")[0]["path"] == ("list" if redirect else "list_then_image")
    assert [image for _, image in model.calls] == [None, b"screen"]


def test_the_list_goes_in_and_a_screenshot_only_when_the_model_asks(make, monkeypatch):
    monkeypatch.setattr(text_brain, "IMAGE", "look")
    monkeypatch.setattr(text_brain.images, "encode", lambda frame, opts: b"jpeg")

    def decide(heard, complete, prompt):
        return {"kind": "look"} if "screenshot:" not in prompt else {"kind": "act", "lines": ["click 500 300"]}
    c, comp, model, log = make(decide, executor=False)
    comp.listed = '#1 link "Main Page" 50,120\n#2 button "" 900,40'
    c.pump.latest, c.pump.latest_capture = object(), 1.0

    async def main():
        await words(c, "Click the gear icon.", True)
        await asyncio.sleep(0.15)
    asyncio.run(main())
    (first, no_image), (second, image) = model.calls[:2]
    assert '#2 button "" 900,40' in first and no_image is None and image == b"jpeg" and "The screenshot:" in second
    assert lines(comp)[0] == ["click 500 300"]


def test_the_timeline_keeps_results_short_and_without_the_old_list(make):
    c, comp, model, log = make(lambda *a: WAIT)
    c.brain.note('you: act ["open wikipedia.org"] → ok: opened\nOn the screen now (click #id):\n#1 link "Main Page" 5,5')
    c.brain.note("note: " + "x" * 1000)
    (_, first), (_, second) = c.brain.timeline
    assert first == 'you: act ["open wikipedia.org"] → ok: opened' and len(second) == text_brain.NOTE_CHARS + 1


def test_a_list_that_comes_late_does_not_hold_the_decision(make):
    c, comp, model, log = make(lambda *a: WAIT)

    async def slow():
        await asyncio.sleep(1)
        return "#1 link new"
    c.elements, c.listed = slow, '#1 link "old"'

    async def main():
        await words(c, "Open Wikipedia.", True)
        await asyncio.sleep(0.35)
    asyncio.run(main())
    assert '#1 link "old"' in model.calls[0][0] and log.kinds("list_late")


def test_the_model_never_scrolls_on_half_an_instant_phrase(make):
    c, comp, model, log = make(lambda *a: {"kind": "act", "lines": ["scroll down 1"]})

    async def main():
        await words(c, "Scroll", False)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert model.asked == [("Scroll", False)] and comp.acts == []


def test_a_breath_between_sentences_is_not_the_end_of_the_request(make):
    """t2, 12-20: "Fill in this form." decided as all of it got made-up values and a submit."""
    def decide(heard, complete, prompt):
        if "Track" in heard:
            return {"kind": "do", "goal": 'Type "Ada Lovelace" into "Full name" and pick "Training" in "Track"'}
        return {"kind": "do", "goal": "Fill in the form with placeholder details"}
    c, comp, model, log = make(decide)
    model.delay = 0.1

    async def main():
        await words(c, "Fill in this form.", True)
        await asyncio.sleep(0.03)
        c.on_voice(True, time.time())  # the next sentence starts before the decision is back
        await words(c, "Name Ada Lovelace", False)
        await asyncio.sleep(0.2)
        before = list(c.fast.goals)
        await words(c, "Name Ada Lovelace. Track training.", True)
        c.on_voice(False, time.time())
        await asyncio.sleep(0.2)
        return before
    assert asyncio.run(main()) == []
    assert c.fast.goals == ['Type "Ada Lovelace" into "Full name" and pick "Training" in "Track"']


@pytest.mark.parametrize("said, kept", [("Fill in this form. Don't submit it.", False),
                                        ("Fill in this form and submit it.", True)])
def test_a_submit_the_user_did_not_ask_for_is_left_out(make, said, kept):
    goal = 'Type "Ada" into "Full name", and click "Submit registration"'
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "do", "goal": goal} if heard else WAIT)

    async def main():
        await words(c, said, True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert c.fast.goals == [goal if kept else 'Type "Ada" into "Full name". Do not submit or send anything.']


def test_no_second_look_at_a_step_while_a_newer_decision_is_coming(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": ["open wikipedia.org"]}
                               if heard == "Open Wikipedia" else WAIT, delay=0.05)

    async def main():
        await words(c, "Open Wikipedia", False)
        await asyncio.sleep(0.04)  # the open runs
        await words(c, "Open Wikipedia and search for WebRTC.", True)
        await asyncio.sleep(0.2)
    asyncio.run(main())
    assert [kw["why"] for kw in log.kinds("brain_decision")] == ["interim", "final"]


# --- verifier 8

def test_a_takeover_mid_sentence_holds_through_the_rest_of_it(make):
    """v8take: a breath inside the sentence took no hold, moved the onset past the takeover, and the sentence's next
    words released it; Sky then typed and searched."""
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": ["open wikipedia.org"]} if heard else WAIT,
                               executor=False)

    async def main():
        t = time.time()
        c.on_voice(True, t - 2)
        c.brain.early, c.acting = True, True  # Sky's early open runs
        await words(c, "Open Wikipedia and search for WebRTC", False)
        c.take_over()  # the user moves the mouse mid-sentence
        c.acting = False
        c.on_voice(False, time.time())
        c.on_voice(True, time.time() + 0.2)  # a breath
        await words(c, "Open Wikipedia and search for WebRTC, the real time video protocol.", True)
        await asyncio.sleep(0.1)
        held = bool(c.held_at)
        c.on_voice(False, time.time())
        c.on_voice(True, time.time() + 1.5)  # they speak again
        await words(c, "Now search Wikipedia for Raspberry Pi.", True)
        return held, bool(c.held_at)
    assert asyncio.run(main()) == (True, False)
    assert comp.acts == []


def test_a_filler_okay_while_still_dictating_is_no_yes(make, monkeypatch):
    """v8okay: the question came while the user was still giving the form; "Okay." then the email and the track."""
    monkeypatch.setattr(agent, "MID_ASK_S", 0.3)
    goals = []

    def decide(heard, complete, prompt):
        if "Email" in heard:
            goals.append(heard)
            return {"kind": "do", "goal": 'Type "ada@example.com" into "Email", pick "Training" in "Track" and click "Submit registration"'}
        return {"kind": "act", "lines": [SUBMIT]} if "Name" in heard else WAIT
    c, comp, model, log = make(decide)

    async def main():
        await breath(c, ["Fill in this form and submit it. Name Ada Lovelace."])
        await asyncio.sleep(0.1)  # asked right after their words
        await breath(c, ["Okay."])
        await asyncio.sleep(0.15)  # longer than an answer's quiet, shorter than a mid-request one
        await breath(c, ["Email ada at example dot com, track Training."])
        await asyncio.sleep(0.6)
    asyncio.run(main())
    assert not [a for a in comp.acts if a.get("ok_id")] and not log.kinds("ok_yes")
    assert goals and c.fast.goals[-1].startswith('Type "ada@example.com" into "Email"') and log.kinds("ok_dropped")


def test_the_same_request_said_again_runs_again(make):
    """v8next: "Click next." twice, 6 s apart: the second was dropped as a repeat."""
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": ['click "Next"']} if heard else WAIT,
                               executor=False)

    async def main():
        await breath(c, ["Click next."])
        await asyncio.sleep(0.15)
        await breath(c, ["Click next."])
        await asyncio.sleep(0.15)
    asyncio.run(main())
    assert lines(comp) == [['click "Next"'], ['click "Next"']] and not log.kinds("brain_repeat")


def test_a_held_step_the_user_declined_is_left_out_not_asked(make):
    """std3 t2: the executor clicked Submit after "Don't submit it"; the computer held it and Sky asked."""
    c, comp, model, log = make(lambda *a: WAIT)

    async def main():
        await words(c, "Fill in this form. Name Ada Lovelace. Don't submit it.", True)
        await asyncio.sleep(0.1)
        c.pending = {"ok_id": "x", "lines": [SUBMIT], "ask": ASK, "source": "fast", "frame_ts": 0, "at": time.time(),
                     "asked": 0.0, "heard": "", "tries": 0}
        c.brain.generate_reply("The executor did part of the goal. " + c.ask_user())
        await asyncio.sleep(0.05)
    asyncio.run(main())
    # Not run and not asked, but said: the user sees it stopped (Roy, 12-21), in a line that is no question.
    assert c.pending is None and log.kinds("ok_unasked")
    assert len(comp.lines) == 1 and comp.lines[0].startswith("Not done: ") and "?" not in comp.lines[0]


def test_no_box_nobody_asked_for_and_spoken_emails_written(make):
    """The dinner box ticked unasked (10 of 31 form runs); "Ada at Example dot com" typed as words (5 of 31)."""
    from sky import fast
    assert "never tick, fill or choose a field they did not mention" in text_brain.SYSTEM
    assert "never tick, fill or pick anything else" in fast.SYSTEM and "never tick" in fast.POINTS
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "do", "goal": 'Type "Ada at Example dot com" into '
                                                                               '"Email", email Ada at Example dot com'}
                               if heard else WAIT)

    async def main():
        await words(c, "Email Ada at Example dot com.", True)
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert c.fast.goals == ['Type "ada@example.com" into "Email", email ada@example.com']


def test_after_a_yes_ran_the_brain_looks_at_the_screen(make, monkeypatch):
    """A submit on the yes the page rejected went by unsaid: whether it took shows only on the screen."""
    monkeypatch.setattr(text_brain.images, "encode", lambda frame, opts: b"jpeg")
    c, comp, model, log = make(lambda *a: {"kind": "say", "text": "The form was not sent: the email is not valid."})
    c.pump.latest, c.pump.latest_capture = object(), 1.0

    async def main():
        c.brain.generate_reply('The user said yes, so this ran: click "Submit registration" → ok: clicked.')
        await asyncio.sleep(0.1)
    asyncio.run(main())
    assert model.calls[0][1] == b"jpeg" and comp.lines == ["The form was not sent: the email is not valid."]


def test_a_model_that_refuses_every_setting_gives_way_to_the_next(monkeypatch):
    """A TTS model 400s on every setting: Sky stayed dead, and each 400 dropped a setting for the whole session."""
    monkeypatch.setenv("SKY_TEXT_MODEL", "gemini-2.5-flash-preview-tts")
    client = Client(refuse={"gemini-2.5-flash-preview-tts"})
    monkeypatch.setattr(text_brain.genai, "Client", lambda **kw: client)
    log = Log()
    flash = text_brain.Flash(log, executor=True)
    assert asyncio.run(flash("hello"))["kind"] == "wait"
    assert flash.names[0] == "gemini-2.5-flash" and log.kinds("text_model_refused") and len(flash.configs) == 6


def test_a_broken_line_or_an_empty_goal_starts_nothing_more(make):
    """std3 t2: "training" sent 7 times with no new words, then an executor goal of just "Click "."""
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "act", "lines": ["training"]} if heard
                               else {"kind": "do", "goal": "Click "})

    async def main():
        await words(c, "Track training.", True)
        await asyncio.sleep(0.2)
    asyncio.run(main())
    assert lines(comp) == [] and c.fast.goals == [] and len(model.asked) == 1


@pytest.mark.parametrize("words, asked", [("hold off on submitting", False), ("I'll submit it myself later", False),
                                          ("send it, not now though", False), ("don't forget to submit it", True),
                                          ("Fill in this form and submit it.", True), ("Don't submit it.", False)])
def test_what_counts_as_asking_for_a_submit(words, asked):
    assert text_brain.asked_risky(words) == asked


def test_an_icon_refused_by_number_is_clicked_by_its_look_next(make):
    """ticon 0/2 (verify8): the agent refuses an unnamed icon by number, and the brain never went on."""
    def decide(heard, complete, prompt):
        if "is an icon with no name" in prompt:
            return {"kind": "act", "lines": ['click "the scissors icon"']}
        return {"kind": "act", "lines": ["click #3"]} if heard else WAIT
    c, comp, model, log = make(decide)
    c.brain.router = lambda text: ("BRAIN", 1.0, False)  # Flash's path, not the fast path's executor
    comp.listed = '#1 button 28,100\n#3 button 116,100\n#13 clickable "intro.mp4" 327,696'

    async def main():
        await words(c, "Cut the clip at the playhead.", True)
        await asyncio.sleep(0.2)
    asyncio.run(main())
    assert lines(comp) == [['click "the scissors icon"']]


def test_the_prompt_teaches_rows_icons_and_saying_only_what_shows():
    """t9reuse picked Bank's then Boss's row; "Deleted." was said when nothing was deleted (verify8 addendum)."""
    for rule in ('click "the scissors icon"', 'name the row in a do', "Say only what a result or the screen shows"):
        assert rule in text_brain.SYSTEM


def test_the_prompt_closes_unasked_permission_notification_and_cookie_popups():
    """Roy (12-21): Gmail's notifications banner got an OK, Chrome's "Show notifications" bubble took the focus."""
    rule = next(line for line in text_brain.SYSTEM.splitlines() if line.startswith("- A popup the user did not ask about"))
    for words in ("notifications", "location, camera or microphone", "cookie banner", '"Block"', '"Reject"',
                  'never "Allow", "Accept"', "Leave every other popup to the user"):
        assert words in rule


def test_a_line_restyled_on_request_and_cleared(make):
    """OpenAI's first scene: "can you hear me?", "write that in red", "make it way bigger", "get rid of that"."""
    answers = {"Can you hear me?": {"kind": "say", "text": "Yes, I can hear you"},
               "Write that in red.": {"kind": "say", "style": {"color": "red"}},
               "Make it way bigger.": {"kind": "say", "text": "Yes, I can hear you", "style": {"size": 48}},
               "Get rid of that.": {"kind": "show", "clear": ["caption"]}}
    c, comp, model, log = make(lambda heard, complete, p: answers.get(heard, WAIT) if complete else WAIT)

    async def main():
        for said in answers:
            await breath(c, [said])
            await asyncio.sleep(0.15)
    asyncio.run(main())
    assert comp.lines == ["Yes, I can hear you"] * 3
    assert comp.styles == [None, {"color": "#ff3b30"}, {"size": 48.0}]  # the computer keeps the red (sky/marks.py)
    assert [json.loads(p) for m, p in comp.rpcs if m == RPC_SHOW] == [{"items": [], "clear": ["caption"]}]
    assert any("you: show → cleared: caption" in p for p, _ in model.calls)  # the next decision knows
    status = [p.split("Current caption: ")[1].splitlines()[0] for p, _ in model.calls]
    assert json.loads(status[3]) == {"text": comp.lines[0], "style": {"color": "#ff3b30", "size": 48}}
    assert status[-1] == "none"


def test_caption_replacement_and_clear_do_not_restyle_history_or_selection(make):
    decisions = iter([{"kind": "say", "text": "New words"}, {"kind": "show", "clear": ["all"]},
                      {"kind": "say", "style": {"size": 40}}])
    c, comp, model, _ = make(lambda heard, *_: next(decisions) if heard else WAIT)
    comp.listed = '#4 field "Notes" focused holds "selected text"'

    async def main():
        await c.brain.say("Original", {"color": "blue"})
        for request in ["Replace your line", "Clear everything", "Make it bigger"]:
            await breath(c, [request])
            await asyncio.sleep(0.08)
    asyncio.run(main())
    assert comp.lines == ["Original", "New words"] and not comp.acts
    assert 'Current caption: {"text": "New words", "style": {}}' in model.calls[1][0]
    last = model.calls[-1][0]
    assert "Current caption: none" in last and "selected text" in last and 'you wrote: "New words"' in last


def test_drawings_go_to_the_computer_and_their_ids_into_the_timeline(make):
    labels = [{"type": "text", "text": "Ryan 0", "x": 300, "y": 120, "id": "ryan"}, {"type": "text", "text": "Luke 0", "x": 700, "y": 120}]
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "show", "items": labels} if heard else WAIT)

    async def main():
        await breath(c, ["Label Luke and Ryan above their heads."])
        await asyncio.sleep(0.2)
    asyncio.run(main())
    assert [json.loads(p) for m, p in comp.rpcs if m == RPC_SHOW] == [{"items": labels, "clear": []}]
    assert log.kinds("show_result") == [{"shown": ["ryan text", "m1 text"], "cleared": [], "errors": []}]
    prompt, _ = model.calls[-1]  # a decision on the result: a step may follow the drawing
    assert "you: show → drawn: ryan text, m1 text" in prompt and comp.acts == []


def test_a_style_the_computer_cannot_show_is_noted_and_the_line_shown_plain(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "say", "text": "Hi", "style": {"color": "mauve"}}
                               if heard else WAIT)

    async def main():
        await breath(c, ["Say hi in mauve."])
        await asyncio.sleep(0.15)
    asyncio.run(main())
    assert comp.lines == ["Hi"] and comp.styles == [None]
    assert any("style not used: unknown color 'mauve'" in what for _, what in c.brain.timeline)


def test_a_style_with_nothing_said_yet_writes_nothing(make):
    c, comp, model, log = make(lambda heard, complete, p: {"kind": "say", "style": {"color": "red"}} if heard else WAIT)

    async def main():
        await breath(c, ["Make it red."])
        await asyncio.sleep(0.15)
    asyncio.run(main())
    assert comp.lines == []


def test_the_model_is_offered_drawing_and_styles():
    props = text_brain.schema(True)["properties"]
    assert "show" in props["kind"]["enum"] and props["items"]["items"]["properties"]["type"]["enum"] == list(marks.SHAPES)
    assert set(props["style"]["properties"]) == {"color", "size"} and props["clear"]["items"] == {"type": "string"}
    for words in ('"show": draws on the screen over any app', '"style" without "text" restyles the line shown now',
                  '"caption" for your line', "0-1000 across and down the screen"):
        assert words in text_brain.SYSTEM


def test_a_goal_the_executor_ended_stuck_is_not_sent_again_until_the_user_speaks(make):
    goal = "Play the 2048 game autonomously until stopped"

    def decide(heard, complete, prompt):
        if heard or "nothing to do" in prompt and "not sent again" not in prompt:
            return {"kind": "do", "goal": goal, "until_stopped": True}
        return WAIT
    c, comp, model, log = make(decide)
    runs = []

    async def run(g, max_steps=None, repeat=False, context=""):
        runs.append(g)
        return "stopped: nothing to do for 20 s; done so far: nothing"
    c.fast.run = run

    async def main():
        await breath(c, ["Play this game yourself."])
        await asyncio.sleep(0.3)
        once = list(runs)
        await breath(c, ["Play this game yourself."])
        await asyncio.sleep(0.3)
        return once
    assert asyncio.run(main()) == [goal]  # its own stuck result did not send it again
    assert runs == [goal, goal]  # the user asking again did
    assert len(log.kinds("brain_stuck_repeat")) == 1
    assert any("not sent again: the executor just ended this same goal stuck" in p for p, _ in model.calls)


@pytest.mark.parametrize("goal, lines", [
    ('Type "Neil" into "Recipients"', ['type "Neil" into "Recipients"']),
    ("Click #12.", ["click #12"]),
    ('Type "Neil" into "To" and press enter', None),  # suggestions may need a look
    ('Open gmail.com and click "Compose"', None),
    ('Type "hi" into the email body', None),
])
def test_a_goal_of_one_click_or_one_field_runs_as_an_act(goal, lines):
    assert text_brain.one_step(goal) == lines


def test_a_one_field_goal_is_an_act_and_the_executor_hears_the_words_and_steps_before_its_goal(make):
    # Roy's Gmail (12-21): told only 'Type "Neil" into "Recipients"', the executor clicked Compose again.
    def decide(heard, complete, prompt):
        if not complete or "you: do" in prompt:
            return WAIT
        if "you: act" in prompt:
            return {"kind": "do", "goal": "Pick Neil from the suggestions"}
        return {"kind": "do", "goal": 'Type "Good morning" into "Subject"'}
    c, comp, model, log = make(decide)

    async def main():
        await words(c, "Write Neil an email, subject good morning.", True)
        await asyncio.sleep(0.4)
    asyncio.run(main())
    assert lines(comp)[0] == ['type "Good morning" into "Subject"'] and log.kinds("brain_do_as_act")
    assert c.fast.goals == ["Pick Neil from the suggestions"]
    assert "Write Neil an email" in c.fast.context and 'Sky just did: act ["type \\"Good morning\\"' in c.fast.context


def test_every_decision_sees_a_small_screenshot(make, monkeypatch):
    # Roy (12-21): understanding comes from the screen, not from rules that make the list hold more.
    monkeypatch.setattr(text_brain.images, "encode", lambda frame, opts: b"jpeg")
    c, comp, model, log = make(lambda *a: WAIT, executor=False)
    c.pump.latest, c.pump.latest_capture = object(), 1.0

    async def main():
        await words(c, "Message Neil.", True)
        await asyncio.sleep(0.15)
    asyncio.run(main())
    assert model.calls and all(image == b"jpeg" and "The screenshot:" in prompt for prompt, image in model.calls)


def test_a_held_step_turned_down_is_not_asked_again_until_the_user_names_it(make):
    # Roy (12-21): he said no to "Send now"; the next four steps that landed on it each asked or said so again.
    c, comp, model, log = make(lambda *a: WAIT)

    def held():
        c.pending = {"ok_id": "x", "lines": [SUBMIT], "ask": ASK, "source": "model", "frame_ts": 0, "at": time.time(),
                     "asked": 0.0, "heard": "", "tries": 0}

    async def main():
        await words(c, "Fill in the form.", True)
        await asyncio.sleep(0.1)
        held()
        await c.brain.ask()  # not asked for: left out, and said once
        await words(c, "Remove everything.", True)
        await asyncio.sleep(0.1)
        held()
        await c.brain.ask()  # again: left out without a word
        once = list(comp.lines)
        await words(c, "Now submit the registration.", True)
        await asyncio.sleep(0.1)
        held()
        await c.brain.ask()  # named: asked
        return once
    once = asyncio.run(main())
    assert len(once) == 1 and once[0].startswith("Not done: ")
    assert comp.lines[-1].startswith("Should I ") and log.kinds("ok_dropped")[0]["why"] == "turned down before"
