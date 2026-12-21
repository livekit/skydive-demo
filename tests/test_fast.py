"""The fast executor's loop without a model server: scripted replies, a fake computer."""

from __future__ import annotations

import asyncio
import re
import time

import numpy as np
import pytest

from sky import fast

calls: list[float] = []  # when each model call was made
histories: list[list[str]] = []  # the history each model call was shown
systems: list[str] = []  # the system prompt of each model call
listings: list[str] = []  # the element list each model call was shown


@pytest.mark.parametrize("raw,line", [
    ("open wikipedia.org", "open wikipedia.org"),
    ('open "https://en.wikipedia.org/wiki/Main_Page"', "open https://en.wikipedia.org/wiki/Main_Page"),
    ("open the menu", ""),
    ('type "Ada" into "Full name"', 'click "Full name"\ntype "Ada"'),
    ("click 0.5, 0.3", "click 500 300"),
    ("click #12", "click #12"),
    ("scroll up 2 #12", "scroll up 2 #12"),
    ('click on #7 "trash can" to delete it', 'click #7 "trash can"'),
    ('type "Ada" into #3', 'click #3\ntype "Ada"'),
])
def test_normalize(raw, line):
    assert fast.normalize(raw) == line


def run(monkeypatch, replies: list[str], computer: list[str], repeat: bool,
        thumb=lambda frame: np.random.rand(2, 2) * 255, points: bool = False, marks=None,
        goal: str = "goal", max_steps=None) -> tuple[str, list[list[str]]]:
    """Run a goal against scripted model replies; the fake computer answers with the given
    statuses. Frames look new each time unless thumb says otherwise."""
    script, statuses, sent = iter(replies), iter(computer), []

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        line = next(script, "wait")
        calls.append(time.time())
        histories.append(list(history))
        systems.append(system)
        listings.append(marks)
        return fast.Step(fast.normalize(line), line, time.time(), None, time.time())

    async def send(lines, frame_ts):
        sent.append(lines)
        return {"status": next(statuses, "ok"), "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0}}

    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "IDLE_S", 0.5)
    monkeypatch.setattr(fast, "FRAME_WAIT_S", 1.0)
    monkeypatch.setattr(fast, "thumb", thumb)
    calls.clear()
    histories.clear()
    systems.clear()
    listings.clear()

    async def main():
        ex = fast.FastExecutor("http://x", send, marks=marks)
        ex.http, ex.points = object(), points

        async def frames():
            while True:
                ex.offer(None, time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        out = await ex.run(goal, repeat=repeat, max_steps=max_steps)
        feeder.cancel()
        return out
    return asyncio.run(main()), sent


def test_one_step_budget_never_types_or_continues_after_a_click(monkeypatch):
    typing = 'type "hello" into #3'
    out, sent = run(monkeypatch, ["click #2", typing], [], False, max_steps=1)
    assert out.startswith("done:") and sent == [["click #2"]]
    for line in (typing, 'type "hello"'):
        out, sent = run(monkeypatch, [line], [], False, max_steps=1)
        assert out.startswith("stopped:") and not sent


def test_repeating_goal_goes_on_after_done(monkeypatch):
    t0 = time.time()

    def thumb(frame):  # a new target in a new place every 0.55 s, after the click's own changes
        th = np.zeros((10, 10))
        th.flat[int((time.time() - t0) / 0.55) % 100] = 100.0
        return th
    out, sent = run(monkeypatch, ["click 1 1", "done", "click 2 2", "done", "click 3 3"], [], repeat=True, thumb=thumb)
    assert sent == [["click 1 1"], ["click 2 2"], ["click 3 3"]] and out.startswith("stopped: nothing to do")


def test_one_off_goal_ends_on_done(monkeypatch):
    out, sent = run(monkeypatch, ["click 1 1", "done", "click 2 2"], [], repeat=False)
    assert sent == [["click 1 1"]] and out.startswith("done")


def test_the_same_click_by_new_ids_is_a_loop(monkeypatch):
    # A list that draws its buttons anew gives them new ids each time (verify7: tcal clicked the small month's "1" four times).
    out, sent = run(monkeypatch, ["click #10", "click #59", "click #108", "click #157"], [], repeat=False)
    assert len(sent) == 3 and out.startswith("stuck")


def test_refused_click_goes_back_for_the_users_ok(monkeypatch):
    out, sent = run(monkeypatch, ['click "Full name"', 'click "Submit"', "click 9 9"], ["ok", "needs_ok"], repeat=False)
    assert len(sent) == 2 and out.startswith("needs the user's OK")



def test_waiting_model_sees_only_frames_that_changed(monkeypatch):
    # After "wait", a frame that looks the same (a spinner turning) is not sent; the next one that changed is.
    t0 = time.time()
    out, sent = run(monkeypatch, ["wait", "click 1 1"], [], repeat=False,
                    thumb=lambda frame: np.full((2, 2), 0.0 if time.time() < t0 + 0.3 else 100.0))
    assert sent == [["click 1 1"]] and len(calls) >= 2 and calls[1] >= t0 + 0.3 and calls[1] - calls[0] > 0.25


def test_wait_on_a_new_screen_gets_a_second_look(monkeypatch):
    # The model says wait to the first frame of a change (it can arrive half-encoded); a frame
    # 0.1 s later goes to it again although nothing changed since.
    t0 = time.time()
    out, sent = run(monkeypatch, ["wait", "wait", "click 1 1"], [], repeat=False,
                    thumb=lambda frame: np.full((2, 2), 0.0 if time.time() < t0 + 0.15 else 100.0))
    assert sent == [["click 1 1"]] and calls[2] - calls[1] < 0.5


def test_failed_command_is_decided_again_at_once(monkeypatch):
    # The screen did not change, so the next decision may use the same frame.
    out, sent = run(monkeypatch, ['type "Ada"', 'click "Full name"'], ["error"], repeat=False)
    assert sent == [['type "Ada"'], ['click "Full name"']] and calls[1] - calls[0] < 0.05


def test_paused_goal_sends_nothing_until_resumed(monkeypatch):
    # The user talks over a one-off goal: its next command waits until they have been heard.
    sent: list[tuple[float, list[str]]] = []

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        await asyncio.sleep(0.02)
        line = 'click "Search"' if not history else "done"
        return fast.Step(fast.normalize(line), line, time.time(), None, time.time())

    async def send(lines, frame_ts):
        sent.append((time.time(), lines))
        return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0}}

    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "thumb", lambda frame: np.zeros((2, 2)))

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()

        async def frames():
            while True:
                ex.offer(None, time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        run = asyncio.create_task(ex.run("goal"))
        await asyncio.sleep(0.005)
        ex.pause()  # while the model decides its first command
        await asyncio.sleep(0.3)
        resumed = time.time()
        ex.resume()
        out = await run
        feeder.cancel()
        return resumed, out
    resumed, out = asyncio.run(main())
    assert out.startswith("done") and [lines for _, lines in sent] == [['click "Search"']] and sent[0][0] >= resumed


def test_animation_does_not_keep_the_model_busy(monkeypatch):
    # One cell turns like a spinner on every frame: after the first look at it (and the second
    # look 0.1 s later that any change gets), only the real change (another cell, 0.3 s in)
    # brings the model back before the 0.5 s re-look.
    t0, tick = time.time(), iter(range(10**6))

    def thumb(frame):
        th = np.zeros((2, 2))
        th[0, 0] = 100.0 * (next(tick) % 2)
        th[1, 1] = 100.0 if time.time() > t0 + 0.3 else 0.0
        return th
    out, sent = run(monkeypatch, ["wait", "wait", "wait", "click 1 1"], [], repeat=False, thumb=thumb)
    assert sent == [["click 1 1"]] and 0.3 <= calls[3] - t0 < 0.45



def test_repeated_keys_use_the_first_repaint_and_keep_four_effects(monkeypatch):
    def board(frame):
        th = np.zeros((50, 80))
        th[10, 10] = len(calls) * 30
        return th

    run(monkeypatch, ["press left"] * 5 + ["press down"], ["ok"] * 5 + ["nack"], True, thumb=board)
    assert histories[-1] == ["press left → the screen changed"] * 4
    assert calls[-1] - calls[0] < 0.3


def test_repeating_goal_remembers_its_steps_and_their_effect_but_no_points(monkeypatch):
    # With its past clicks' points in view, it clicked them again on empty screens (T7s); with no memory at all, it
    # pressed down hundreds of times on a 2048 board that no longer moved (Roy, 12-21).
    t0 = time.time()

    def thumb(frame):
        th = np.zeros((10, 10))
        th.flat[int((time.time() - t0) / 0.55) % 100] = 100.0
        return th
    out, sent = run(monkeypatch, ["click 1 1", "press down", "click 2 2"], [], repeat=True, thumb=thumb)
    seen = [h for hs in histories for h in hs]
    assert len(sent) == 3 and seen and all(re.fullmatch(r"(a click|press down) → (the screen changed|nothing changed)", h) for h in seen)


@pytest.mark.parametrize("repeat,points,prompt", [(True, True, fast.POINTS), (True, False, fast.SYSTEM),
                                                   (False, True, fast.SYSTEM)])
def test_a_repeating_goal_on_a_desktop_clicks_by_points(monkeypatch, repeat, points, prompt):
    # T7 on the desktop: the page's labels were not in accessibility yet, and 4 label clicks missed.
    run(monkeypatch, ["wait"], [], repeat=repeat, points=points)
    assert systems and set(systems) == {prompt.replace(fast.BROWSER_SCREEN, fast.DESKTOP_SCREEN) if points else prompt}
    assert 'click "' not in fast.POINTS.split("\ntype")[0] and "click X Y" in fast.POINTS


def test_repeating_goal_does_not_retry_a_failed_click_on_the_same_screen(monkeypatch):
    # A target gone before the click ("nothing visible matches"): the same frame would get the same answer.
    t0 = time.time()
    out, sent = run(monkeypatch, ['click "Undo"', 'click "Undo"'], ["error"], repeat=True,
                    thumb=lambda frame: np.full((2, 2), 0.0 if time.time() < t0 + 0.3 else 100.0))
    assert len(sent) == 2 and calls[1] - calls[0] >= 0.25


def test_held_command_keeps_the_goal(monkeypatch):
    # Cut off while the user talked about something else: the goal goes on.
    out, sent = run(monkeypatch, ["click 1 1", "click 2 2"], ["held", "nack"], repeat=False)
    assert sent == [["click 1 1"], ["click 2 2"]] and out.startswith("stopped: did it")


def test_retarget_changes_the_goal_of_the_running_loop(monkeypatch):
    goals: list[str] = []

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        goals.append(goal)
        await asyncio.sleep(0.02)
        return fast.Step("wait", "wait", time.time(), None, time.time())
    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "thumb", lambda frame: np.random.rand(2, 2) * 255)

    async def main():
        ex = fast.FastExecutor("http://x", None)
        ex.http = object()

        async def frames():
            while True:
                ex.offer(None, time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        task = asyncio.create_task(ex.run("Click the blue button every time", repeat=True))
        await asyncio.sleep(0.1)
        ex.retarget("Click the blue button every time it appears")
        await asyncio.sleep(0.1)
        ex.stop()
        await task
        feeder.cancel()
    asyncio.run(main())
    assert goals[0] == "Click the blue button every time" and goals[-1] == "Click the blue button every time it appears"


@pytest.mark.parametrize("spinning, clicks", [(True, 0), (False, 1)])
def test_repeating_goal_does_not_click_what_keeps_moving(monkeypatch, spinning, clicks):
    # A loading spinner turns where the model would click: no target (T7 clicked one's centre).
    sent: list[list[str]] = []
    tick = iter(range(10**6))

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        await asyncio.sleep(0.03)  # newer frames come meanwhile
        return fast.Step("click 50 50", "click 50 50", time.time(), None, time.time())

    async def send(lines, frame_ts):
        sent.append(lines)
        return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0}}

    def thumb(frame):  # the spinner turns through 7 looks, one a frame
        th = np.zeros((10, 10))
        th[0, 0] = 30.0 * (frame % 7) if spinning else 100.0
        return th
    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "thumb", thumb)

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()

        async def frames():
            while True:
                ex.offer(next(tick), time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        task = asyncio.create_task(ex.run("Click the blue button every time it appears", repeat=True))
        await asyncio.sleep(0.2)
        ex.stop()
        await task
        feeder.cancel()
    asyncio.run(main())
    assert len(sent) == clicks


def test_new_target_in_the_last_ones_place_is_clicked(monkeypatch):
    # The click's own marks are no target, but a new button where the last one was is (T7 missed one).
    sent: list[float] = []
    t0 = time.time()

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        await asyncio.sleep(0.02)
        return fast.Step("click 50 50", "click 50 50", time.time(), None, time.time())

    async def send(lines, frame_ts):
        sent.append(time.time() - t0)
        return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0}}

    def thumb(frame):  # a target, gone once clicked, a new one in its place at 0.7 s
        th = np.zeros((10, 10))
        t = time.time() - t0
        th[0, 0] = 100.0 if t < 0.1 else 0.0 if t < 0.7 else 200.0
        return th
    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "thumb", thumb)

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()

        async def frames():
            while True:
                ex.offer(None, time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        task = asyncio.create_task(ex.run("Click the blue button every time it appears", repeat=True))
        await asyncio.sleep(1.0)
        ex.stop()
        await task
        feeder.cancel()
    asyncio.run(main())
    assert len(sent) >= 2 and 0.7 < sent[1] < 0.8, sent


@pytest.mark.parametrize("then, second", [("click 800 800", True), ("click 100 100", False)])
def test_a_button_that_jumps_when_hit_is_clicked_where_it_went_but_the_ring_is_not(monkeypatch, then, second):
    # S8b: the hit button comes back elsewhere at once, and was refused as the click's own until it jumped again.
    sent: list[tuple[float, list[str]]] = []
    t0 = time.time()

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        await asyncio.sleep(0.02)
        line = "click 100 100" if not sent else then
        return fast.Step(line, line, time.time(), None, time.time())

    async def send(lines, frame_ts):
        sent.append((time.time() - t0, lines))
        return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0},
                "at": [100, 100]}

    def thumb(frame):  # 16 px cells of a 1280x800 screen: the button at (100, 100) until hit, then the ring there
        th = np.zeros((50, 80))
        th[5, 8] = 30.0 if sent else 200.0
        th[40, 64] = 200.0 if sent else 0.0
        return th
    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "thumb", thumb)

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()

        async def frames():
            while True:
                ex.offer(None, time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        task = asyncio.create_task(ex.run("Click the blue button every time it appears", repeat=True))
        await asyncio.sleep(0.6)
        ex.stop()
        await task
        feeder.cancel()
    asyncio.run(main())
    if second:
        assert len(sent) >= 2 and sent[1][1] == ["click 800 800"] and sent[1][0] - sent[0][0] < 0.3, sent
    else:
        assert len(sent) == 1, sent


@pytest.mark.parametrize("enabled, jump", [(False, True), (True, True), (True, False)])
def test_repeat_capture_before_settle(monkeypatch, enabled, jump):
    monkeypatch.setattr(fast, "EARLY_CLICK", enabled)
    monkeypatch.setattr(fast, "thumb", lambda frame: frame)
    events = []
    ex = fast.FastExecutor("http://x", None, lambda kind, **kw: events.append(kw))
    before = np.zeros((50, 80))
    before[5, 8] = 200
    painted = np.zeros_like(before)
    painted[5, 8] = 30
    if jump:
        painted[40, 64] = 200

    async def main():
        ex._settled = 1 + 1 / 60
        ex.offer(painted, 1.008)
        asyncio.get_running_loop().call_soon(ex.offer, painted, 1.14)
        return await ex._next_frame(1, None, 0, (before, [100, 100], 1))

    _, ts, _, _ = asyncio.run(main())
    assert events[0]["offset_ms"] == 8 and events[0]["jump"] == jump
    assert ts == (1.008 if enabled and jump else 1.14)
    if jump and not enabled:
        assert events[-1]["matches_settled"]


def test_the_frame_after_a_click_gets_a_look_when_no_newer_one_comes(monkeypatch):
    # S8b: the click's own frame came before it settled, the browser sent it once more and then nothing for
    # a second (the screen kept still), and the button that jumped waited for that second.
    sent: list[tuple[float, list[str]]] = []
    t0 = time.time()

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        await asyncio.sleep(0.02)
        line = "click 100 100" if jpeg == b"A" else "click 800 800"
        return fast.Step(line, line, time.time(), None, time.time())

    def thumb(frame):
        th = np.zeros((50, 80))
        th[5, 8] = 200.0 if frame == "A" else 30.0
        th[40, 64] = 0.0 if frame == "A" else 200.0
        return th
    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: frame.encode())
    monkeypatch.setattr(fast, "thumb", thumb)

    async def main():
        ex = fast.FastExecutor("http://x", None)

        async def send(lines, frame_ts):
            sent.append((time.time() - t0, lines))
            asyncio.get_running_loop().call_later(0.035, lambda: ex.offer("B", time.time()))
            return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0},
                    "at": [100, 100]}
        ex.send, ex.http = send, object()
        ex.offer("A", time.time())
        task = asyncio.create_task(ex.run("Click the blue button every time it appears", repeat=True))
        await asyncio.sleep(0.5)
        ex.stop()
        await task
    asyncio.run(main())
    assert len(sent) >= 2 and sent[1][1] == ["click 800 800"] and sent[1][0] - sent[0][0] < 0.13, sent


def test_a_change_during_a_look_gets_its_own_look_at_once(monkeypatch):
    # T7: the target came while the model looked at an older frame, and waited ~110 ms for that answer.
    sent: list[tuple[float, list[str]]] = []
    t0 = time.time()

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        target = jpeg == b"target"
        await asyncio.sleep(0.02 if target else 0.15)
        line = 'click "Go"' if target else "click 10 10"
        return fast.Step(line, line, time.time(), None, time.time())

    async def send(lines, frame_ts):
        sent.append((time.time() - t0, lines))
        return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0}}

    def thumb(frame):
        return np.full((10, 10), 200.0 if frame == "target" else 0.0)
    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: frame.encode())
    monkeypatch.setattr(fast, "thumb", thumb)

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()

        async def frames():
            while True:
                ex.offer("target" if time.time() - t0 > 0.05 else "empty", time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        task = asyncio.create_task(ex.run("Click the blue button every time it appears", repeat=True))
        await asyncio.sleep(0.3)
        ex.stop()
        await task
        feeder.cancel()
    asyncio.run(main())
    assert sent[0][1] == ['click "Go"'] and sent[0][0] < 0.12, sent
    assert ["click 10 10"] not in [lines for _, lines in sent]


def test_a_repeating_goal_does_not_click_from_an_old_frame(monkeypatch):
    # T7: a still screen's newest frame was 1 s old; "Hello" from it was clicked just after it went.
    sent: list[list[str]] = []
    stamps = iter([time.time() - 1.0] + [time.time() + 0.1 * i for i in range(1, 10**4)])

    async def step(http, url, jpeg, goal, history, model, system=fast.SYSTEM, marks="", context=""):
        return fast.Step('click "Hello"', 'click "Hello"', time.time(), None, time.time())

    async def send(lines, frame_ts):
        sent.append(frame_ts)
        return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0}}

    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "thumb", lambda frame: np.zeros((10, 10)))

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()
        ex.offer(None, next(stamps))
        task = asyncio.create_task(ex.run("Click Hello every time it appears", repeat=True))
        await asyncio.sleep(0.05)
        ex.offer(None, time.time())
        await asyncio.sleep(0.05)
        ex.stop()
        await task
    asyncio.run(main())
    assert len(sent) == 1 and time.time() - sent[0] < 0.2


def test_server_url_is_read_per_session_from_fast_up_file(tmp_path, monkeypatch):
    # The worker started with the old GPU's URL in its environment; the GPU came back under a new one.
    monkeypatch.setenv("SKY_FAST_URL", "https://old.modal.host")
    url = tmp_path / "url"
    url.write_text("https://new.modal.host\n")
    assert fast.server_url(url) == "https://new.modal.host"
    url.write_text("")
    assert fast.server_url(url) is None
    assert fast.server_url(tmp_path / "none") == "https://old.modal.host"


LIST = '#1 button "Previous month" 20,60\n#2 button 60,60'


def test_a_one_off_goal_sees_the_element_list_and_clicks_by_id(monkeypatch):
    asked = []

    async def marks():
        asked.append(time.time())
        return LIST
    out, sent = run(monkeypatch, ["click #1", "done"], [], repeat=False, marks=marks)
    assert sent == [["click #1"]] and out.startswith("done")
    assert listings == [LIST, LIST] and set(systems) == {fast.MARKS} and len(asked) == 2
    assert "click #12" in fast.MARKS and "click #12" not in fast.SYSTEM


@pytest.mark.parametrize("listed", ["", None])
def test_without_a_list_the_prompt_is_as_before(monkeypatch, listed):
    async def marks():
        return listed
    run(monkeypatch, ["done"], [], repeat=False, marks=marks if listed is not None else None)
    assert systems == [fast.SYSTEM] and listings == [""]


def test_a_repeating_goal_gets_no_list(monkeypatch):
    async def marks():
        pytest.fail("listed for a repeating goal")
    run(monkeypatch, ["wait"], [], repeat=True, marks=marks)
    assert systems and set(listings) == {""}


@pytest.mark.parametrize("goal,line,sent", [
    ("Delete the clip", "click #2", "click #2 'Delete the clip'"),  # #2 has no name
    ("Delete the clip", "click 60 60", "click 60 60 'Delete the clip'"),
    ("Delete the clip", "click #1", "click #1"),  # named: the computer judges its name
    ("Delete the clip", 'click #2 "trash can"', 'click #2 "trash can"'),  # says what it hits
    ("Delete the clip", 'click "Trash"', 'click "Trash"'),
    ("Show me December 1", "click #2", "click #2"),
])
def test_in_a_goal_that_deletes_a_click_on_something_unnamed_says_the_goal(monkeypatch, goal, line, sent):
    assert fast.says_what(line, goal, LIST) == sent

    async def marks():
        return LIST
    out, got = run(monkeypatch, [line, "done"], [], repeat=False, marks=marks, goal=goal)
    assert got == [[sent]]


def test_the_list_comes_after_the_screenshot():
    text = [c for c in fast.messages(b"", "goal", [], fast.MARKS, LIST)[1]["content"] if c["type"] == "text"]
    assert text[-1]["text"] == f"Elements on the screen:\n{LIST}\nNext command:"
    assert fast.messages(b"", "goal", [])[1]["content"][-1]["text"] == "Next command:"


@pytest.mark.parametrize("raw,found", [
    ('click 512 88 "trash can"', (512.0, 88.0, "trash can", 7.0)),
    ("click(512, 88)", (512.0, 88.0, "", 7.0)),
    ("none", None),
])
def test_locate_finds_a_point_and_reads_what_is_there(monkeypatch, raw, found):
    seen = {}

    async def step(http, url, jpeg, goal, history, model, max_tokens=20, system=fast.SYSTEM, marks="", context=""):
        seen.update(goal=goal, system=system)
        return fast.Step(fast.normalize(raw), raw, time.time(), None, time.time())
    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    ex = fast.FastExecutor("http://x", None)
    ex.http = object()
    ex.offer(None, 7.0)
    assert asyncio.run(ex.locate("the trash icon")) == found
    assert seen == {"goal": "find the trash icon", "system": fast.LOCATE}


@pytest.mark.parametrize("found,sent", [
    ((500.0, 80.0, "bold", 3.0), [['click "B"', 'type "x"'], ["click 500 80 'B (bold)'", 'type "x"']]),
    (None, [['click "B"', 'type "x"']]),
])
def test_a_name_nothing_bears_is_found_by_sight(found, sent):
    # 12-20 baseline: the executor asked for "B", "Cut" and "Delete" three times each and never found them.
    got = []

    async def send(lines, frame_ts):
        got.append(lines)
        missing = lines[0] == 'click "B"'
        return {"status": "error" if missing else "ok", "timing": {},
                "results": ["failed: nothing visible matches 'B'; visible: []"] if missing else ["clicked", "typed"]}

    async def locate(what):
        return found

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.locate = locate
        return await ex.by_sight(['click "B"', 'type "x"'], await send(['click "B"', 'type "x"'], 1.0), send)
    out = asyncio.run(main())
    assert got == sent
    assert out["results"][0] == ("nothing is named 'B'; found by sight at (500, 80)" if found else
                                 "failed: nothing visible matches 'B'; visible: []; nothing on the screen looks like 'B' either")


@pytest.mark.parametrize("repeat,looked", [(False, True), (True, False)])  # T7s: a target gone is no name to look for
def test_only_a_one_off_goal_looks_by_sight(monkeypatch, repeat, looked):
    calls = []

    async def by_sight(self, lines, out, send):
        calls.append(lines)
        return out
    monkeypatch.setattr(fast.FastExecutor, "by_sight", by_sight)
    run(monkeypatch, ['click "B"', "done"], ["error"], repeat=repeat)
    assert bool(calls) == looked


class Post:
    """aiohttp's post, answering one chat completion."""

    def __init__(self, text):
        self.text, self.body = text, None

    def post(self, url, json):
        self.body = json
        reply = self.text

        class R:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            def raise_for_status(self):
                pass

            async def json(self):
                return {"choices": [{"message": {"content": reply}}]}
        return R()


def test_read_names_the_icon_in_a_crop():
    http = Post(' "trash can". ')
    assert asyncio.run(fast.read(http, "http://x", b"jpeg")) == "trash can"
    assert http.body["messages"][0]["content"] == fast.READ and http.body["max_tokens"] == 8


def moving(every: float = 0.05):
    """A thumb where something new shows every `every` s, in a cell that kept still before."""
    t0 = time.time()

    def thumb(frame):
        th = np.zeros((10, 10))
        th.flat[int((time.time() - t0) / every) % 100] = 100.0
        return th
    return thumb


@pytest.mark.parametrize("repeat", [False, True])
def test_a_line_that_failed_twice_is_not_sent_again(monkeypatch, repeat):
    # play2048 (12-21): a repeating goal sent 'click "New Game"' 60 times in 40 s, each "no element labeled".
    out, sent = run(monkeypatch, ['click "New Game"'] * 20, ["error"] * 20, repeat=repeat, thumb=moving())
    assert sent == [['click "New Game"']] * 2 and out.startswith('stuck: click "New Game" failed 2 times (did it)'), out


def test_a_repeating_goal_goes_on_past_a_target_asked_for_once_it_was_gone(monkeypatch):
    # T7: a target clicked once is asked for again 1-2 times after it went; the next targets are clicked.
    out, sent = run(monkeypatch, ['click "Next"', 'click "Next"', 'click "Next"', 'click "Delta"', 'click "Next"'],
                    ["error", "error", "ok", "ok"], repeat=True, thumb=moving())
    assert sent == [['click "Next"'], ['click "Next"'], ['click "Delta"'], ['click "Next"']] and not out.startswith("stuck")


def test_a_command_that_ran_clears_the_failures(monkeypatch):
    out, sent = run(monkeypatch, ['click "A"', 'click "A"', "press down", 'click "A"'], ["error", "error", "ok", "error"],
                    repeat=False)
    assert sent == [['click "A"'], ['click "A"'], ["press down"], ['click "A"']]


def test_a_missing_url_file_after_a_gpu_ran_means_no_executor(tmp_path, monkeypatch):
    from sky import fast
    monkeypatch.setenv("SKY_FAST_URL", "https://old.example")
    url = tmp_path / "url"
    assert fast.server_url(url) == "https://old.example"  # never ran here: the worker's own URL
    (tmp_path / "serve-010101.log").write_text("")
    assert fast.server_url(url) is None  # a GPU ran and its file is gone: stopped or warming, not the old URL
    url.write_text("https://new.example\n")
    assert fast.server_url(url) == "https://new.example"


def test_the_words_and_steps_before_the_goal_come_first_and_a_desktop_is_no_browser():
    # Roy's Gmail (12-21): told it saw a browser and given one line, it opened a second new message.
    context = 'Words heard: the user: "Write Neil an email"\nSky just did: act ["click \\"Compose\\""] → ok\n'
    first = fast.messages(b"", "goal", [], fast.MARKS, LIST, context)[1]["content"][0]["text"]
    assert first.startswith(context + "Goal: goal\n")
    assert fast.BROWSER_SCREEN in fast.SYSTEM and fast.BROWSER_SCREEN in fast.MARKS and fast.BROWSER_SCREEN in fast.POINTS
