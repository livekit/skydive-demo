"""Offline executor replays with a scripted Inference stream."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest
from livekit.agents import inference

from sky import fast


class Client:
    def __init__(self, *answers, tokens=4):
        self.answers = iter(answers)
        self.tokens = tokens
        self.calls = []
        self.aclose = AsyncMock()

    @asynccontextmanager
    async def chat(self, **options):
        self.calls.append(options)

        async def chunks():
            answer = next(self.answers)
            yield SimpleNamespace(delta=None, usage=None)
            for part in answer:
                if isinstance(part, Exception):
                    raise part
                yield SimpleNamespace(delta=SimpleNamespace(content=part), usage=None)
            if self.tokens is not None:
                yield SimpleNamespace(delta=None, usage=SimpleNamespace(prompt_tokens=43, completion_tokens=self.tokens))

        yield chunks()


@pytest.mark.parametrize("reply,expected", [
    ("click #7", "click #7"), ("click 0.45 0.6", "click 450 600"), ("press tab", "press tab"), ("done", "done"),
])
def test_same_frame_and_marks_on_both_transports(reply, expected):
    async def content():
        yield b"data: " + json.dumps({"choices": [{"delta": {"content": reply}}]}).encode()

    sent = []

    @asynccontextmanager
    async def post(url, json):
        sent.append(json["messages"])
        yield SimpleNamespace(status=200, content=content())

    args = b"frame", "choose save", ["opened"]
    client = Client([reply])
    options = dict(system=fast.MARKS, marks='#7 button "Save" 450,600')
    direct = asyncio.run(fast.step(SimpleNamespace(post=post), "offline", *args, **options))
    gateway = asyncio.run(fast.inference_step(client, *args, **options))
    assert direct.line == gateway.line == expected
    system, goal, visual = client.calls[0]["chat_ctx"].items
    before, image, after = sent[0][1]["content"]
    assert system.content == [sent[0][0]["content"]]
    assert goal.content == [before["text"]]
    assert visual.content[0].image == image["image_url"]["url"]
    assert visual.content[1] == after["text"]


def test_step():
    client = Client(["click ", "#7"])
    s = asyncio.run(fast.inference_step(client, b"abc", "save", ["opened"], system=fast.MARKS,
                                       marks="#7 Save", context="Editor\n"))
    assert s.line == s.raw == "click #7"
    assert s.sent <= s.first <= s.done
    assert (s.prompt_tokens, s.completion_tokens) == (43, 4)
    call, = client.calls
    assert call["conn_options"].max_retry == 0
    assert call["extra_kwargs"] == {"temperature": 0, "stop": ["\n"], "max_tokens": 20}
    system, goal, user = call["chat_ctx"].items
    assert system.content == [fast.MARKS]
    before, = goal.content
    image, after = user.content
    assert before == "Editor\nGoal: save\nDone so far:\n- opened\nScreen:"
    assert image.image == "data:image/jpeg;base64,YWJj"
    assert after == "Elements on the screen:\n#7 Save\nNext command:"


@pytest.mark.parametrize("raw,tokens", [('click #7 "trash', 4), ("click 123 4", 20), ("click 123 4", None),
                                         ('type "x" into', 4)])
def test_incomplete(raw, tokens):
    assert not asyncio.run(fast.inference_step(Client([raw], tokens=tokens), b"x", "test", [])).line


@pytest.fixture
def executor(monkeypatch):
    monkeypatch.setattr(fast, "to_jpeg", lambda frame: b"abc")
    monkeypatch.setattr(fast, "thumb", lambda frame: np.zeros((2, 2)))
    monkeypatch.setattr(fast.aiohttp, "ClientSession", lambda **kw: pytest.fail("unexpected Holo connection"))

    def make(client, once=False):
        def create(model):
            assert model == "provider/model"
            return client

        monkeypatch.setattr(inference, "LLM", create)
        ex = fast.FastExecutor("", AsyncMock(return_value={"status": "nack", "results": ["takeover"]}),
                               inference_model="provider/model", once=once)
        ex.offer(None, time.time())
        return ex

    return make


def test_once_and_late_holo(executor, monkeypatch):
    client = Client(["wait"], ["click #7"])
    ex = executor(client, once=True)

    async def main():
        await ex.warm()
        assert "Holo" in await ex.run("repeat", repeat=True)
        assert await ex.run("save") == "stopped: takeover"
        assert ex.send.call_args.args[0] == ["click #7"]
        ex.http = AsyncMock()
        ex._health = AsyncMock(side_effect=TimeoutError)
        with pytest.raises(TimeoutError):
            await ex.attach_holo("http://dead")
        assert not ex.url
        ex._health = AsyncMock()
        await ex.attach_holo("http://holo/")
        direct = AsyncMock(return_value=fast.Step("press tab", "press tab", 0, None, 0))
        monkeypatch.setattr(fast, "step", direct)
        assert await ex.run("repeat", repeat=True) == "stopped: takeover"
        assert direct.call_args.args[1] == ex.url
        assert ex.send.call_args.args[0] == ["press tab"]
        assert len(client.calls) == 2
        await ex.close()
        client.aclose.assert_awaited_once()

    asyncio.run(main())


def test_by_sight_confirmation(executor):
    client = Client(['click "icon"'], ['click 512 88 "trash can"'])
    ex = executor(client)
    ex.send.side_effect = [{"status": "error", "results": ["failed: nothing visible matches icon"]},
                           {"status": "needs_ok", "ask": "delete?", "results": ["blocked"]}]
    assert "needs the user's OK" in asyncio.run(ex.run("click icon"))
    assert ex.send.call_args.args[0] == ["click 512 88 'icon (trash can)'"]
    assert client.calls[1]["extra_kwargs"]["max_tokens"] == 24
    assert client.calls[1]["chat_ctx"].items[0].content == [fast.LOCATE]


def test_interrupted_stream_never_sends(executor):
    ex = executor(Client(["press tab", RuntimeError("interrupted")]), once=True)
    ex.url = "http://holo"
    assert "interrupted" in asyncio.run(ex.run("next"))
    ex.send.assert_not_awaited()


def test_repeat_drops_stale_point(executor, monkeypatch):
    client = Client(["click 123 456"])
    ex = executor(client)
    ex.points = True
    ex.offer(None, time.time() - fast.OLD_S - 1)
    monkeypatch.setattr(fast, "FRAME_WAIT_S", 0.1)
    assert "no new screen" in asyncio.run(ex.run("repeat", repeat=True))
    assert client.calls[0]["chat_ctx"].items[0].content == [fast.POINTS.replace(fast.BROWSER_SCREEN, fast.DESKTOP_SCREEN)]
    ex.send.assert_not_awaited()
