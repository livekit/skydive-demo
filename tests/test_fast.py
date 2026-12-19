"""The fast executor's loop without a model server: scripted replies, a fake computer."""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest

from sky import fast

calls: list[float] = []  # when each model call was made


@pytest.mark.parametrize("raw,line", [
    ("open wikipedia.org", "open wikipedia.org"),
    ('open "https://en.wikipedia.org/wiki/Main_Page"', "open https://en.wikipedia.org/wiki/Main_Page"),
    ("open the menu", ""),
    ('type "Ada" into "Full name"', 'click "Full name"\ntype "Ada"'),
    ("click 0.5, 0.3", "click 500 300"),
])
def test_normalize(raw, line):
    assert fast.normalize(raw) == line


def run(monkeypatch, replies: list[str], computer: list[str], repeat: bool,
        thumb=lambda frame: np.random.rand(2, 2) * 255) -> tuple[str, list[list[str]]]:
    """Run a goal against scripted model replies; the fake computer answers with the given
    statuses. Frames look new each time unless thumb says otherwise."""
    script, statuses, sent = iter(replies), iter(computer), []

    async def step(http, url, jpeg, goal, history, model):
        line = next(script, "wait")
        calls.append(time.time())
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

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()

        async def frames():
            while True:
                ex.offer(None, time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        out = await ex.run("goal", repeat=repeat)
        feeder.cancel()
        return out
    return asyncio.run(main()), sent


def test_repeating_goal_goes_on_after_done(monkeypatch):
    out, sent = run(monkeypatch, ["click 1 1", "done", "click 2 2", "done", "click 3 3"], [], repeat=True)
    assert sent == [["click 1 1"], ["click 2 2"], ["click 3 3"]] and out.startswith("stopped: nothing to do")


def test_one_off_goal_ends_on_done(monkeypatch):
    out, sent = run(monkeypatch, ["click 1 1", "done", "click 2 2"], [], repeat=False)
    assert sent == [["click 1 1"]] and out.startswith("done")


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

    async def step(http, url, jpeg, goal, history, model):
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


def test_a_change_cancels_a_look_made_while_waiting(monkeypatch):
    # The 0.5 s re-look is under way when the target appears: the target gets its own look at
    # once instead of waiting for that call to end.
    t0, started = time.time(), []

    async def step(http, url, jpeg, goal, history, model):
        started.append(time.time() - t0)
        await asyncio.sleep(0.3)
        line = "click 1 1" if len(started) >= 3 else "wait"
        return fast.Step(fast.normalize(line), line, time.time(), None, time.time())

    async def send(lines, frame_ts):
        return {"status": "ok", "results": ["did it"], "timing": {"ready_to_start_ms": 0, "execution_ms": 0}}

    monkeypatch.setattr(fast, "step", step)
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"")
    monkeypatch.setattr(fast, "thumb", lambda frame: np.full((2, 2), 0.0 if time.time() < t0 + 0.65 else 100.0))

    async def main():
        ex = fast.FastExecutor("http://x", send)
        ex.http = object()

        async def frames():
            while True:
                ex.offer(None, time.time())
                await asyncio.sleep(0.01)
        feeder = asyncio.create_task(frames())
        await ex.run("goal")
        feeder.cancel()
    asyncio.run(main())
    # looks: the first frame (0 s, wait), the re-look (0.5 s, cancelled at 0.65 s), the change (0.65 s, click)
    assert len(started) >= 3 and 0.45 < started[1] < 0.55 and 0.65 <= started[2] < 0.7
