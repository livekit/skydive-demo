import asyncio

import pytest
from livekit.agents import APIStatusError

from sky import fast, routes


class Client:
    """Answers 429 to the first key it is signed with, then one complete step."""

    def __init__(self):
        self._opts = type("Opts", (), {"api_key": "", "api_secret": ""})()
        self.signed = []

    def chat(self, **_):
        self.signed.append(self._opts.api_key)
        client = self

        class Stream:
            async def __aenter__(self):
                if len(client.signed) == 1:
                    raise APIStatusError("rate limited", status_code=429)
                return self

            async def __aexit__(self, *a):
                return False

            def __aiter__(self):
                async def gen():
                    yield type("C", (), {"delta": type("D", (), {"content": "click 1 2"})(),
                                         "usage": type("U", (), {"prompt_tokens": 9, "completion_tokens": 4})()})()
                return gen()

        return Stream()


@pytest.fixture
def two_keys(monkeypatch):
    monkeypatch.setattr(routes, "_at", 0)
    for n, k in (("", "a"), ("_2", "b")):
        monkeypatch.setenv("LIVEKIT_INFERENCE_API_KEY" + n, k)
        monkeypatch.setenv("LIVEKIT_INFERENCE_API_SECRET" + n, k + "-secret")


def test_executor_moves_to_the_next_key_after_a_429(two_keys):
    client = Client()
    step = asyncio.run(fast.inference_step(client, b"jpeg", "Click it", []))
    assert client.signed == ["a", "b"] and step.line
    assert routes.use_key(Client()) == ("b", "b-secret")


def test_rotation_happens_once_when_calls_hit_the_limit_together(two_keys):
    used = routes.use_key(Client())
    assert routes.rotate(used) and routes.rotate(used)
    assert routes.use_key(Client()) == ("b", "b-secret")


def test_one_key_raises_the_429(monkeypatch):
    monkeypatch.setattr(routes, "_at", 0)
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_KEY", "a")
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_SECRET", "a-secret")
    for n in ("_2", "_3", "_4"):
        monkeypatch.delenv("LIVEKIT_INFERENCE_API_KEY" + n, raising=False)
    with pytest.raises(APIStatusError):
        asyncio.run(fast.inference_step(Client(), b"jpeg", "Click it", []))


def test_every_key_limited_raises_the_last_429(two_keys):
    client = Client()
    client.chat = lambda **_: (_ for _ in ()).throw(APIStatusError("credits", status_code=429))
    with pytest.raises(APIStatusError):
        asyncio.run(fast.inference_step(client, b"jpeg", "Click it", []))
