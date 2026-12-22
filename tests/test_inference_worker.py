"""Exercise the worker and SDK together, replacing the network at the HTTP boundary."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2 as httpx
import pytest
from livekit.agents import APIStatusError

from sky import agent, text_brain


@pytest.mark.parametrize("reject", [False, True])
def test_full_worker(monkeypatch, reject):
    for key, value in {
        "SKY_BRAIN": "text", "SKY_INFERENCE": "1", "SKY_FAST_URL": "https://old.invalid",
        "LIVEKIT_INFERENCE_API_KEY": "fake", "LIVEKIT_INFERENCE_API_SECRET": "x" * 32,
        "LIVEKIT_INFERENCE_URL": "https://gateway.invalid/v1",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("SKY_INFERENCE_EXECUTOR_MODEL", raising=False)
    monkeypatch.delenv("SKY_TEXT_MODEL", raising=False)
    calls, events, shutdown = [], {}, []
    ready = asyncio.Event()

    def log(kind, **kw):
        events[kind] = kw
        if kind in ("text_model_ready", "text_model_failed"):
            ready.set()

    def unexpected(*a, **kw):
        pytest.fail("direct backend in full mode")

    async def send(self, request, **kwargs):
        assert request.url.host == "gateway.invalid"
        body = json.loads(request.content)
        calls.append(body)
        if reject and "stop" in body:
            return httpx.Response(403, request=request, json={"error": {"message": "not allowed"}})
        text = '{"kind":"wait"}' if "response_format" in body else "wait"
        chunk = dict(id="fake", choices=[dict(index=0, delta=dict(content=text), finish_reason="stop")])
        usage = dict(id="fake", choices=[], usage=dict(prompt_tokens=80, completion_tokens=4, total_tokens=84))
        return httpx.Response(200, request=request, headers={"Content-Type": "text/event-stream"},
                              content=f"data: {json.dumps(chunk)}\n\ndata: {json.dumps(usage)}\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(agent, "EventLog", lambda path: log)
    monkeypatch.setattr(agent, "server_url", unexpected)
    monkeypatch.setattr(agent, "_follow_gpu", unexpected)
    monkeypatch.setattr(agent.deepgram, "STT", unexpected)
    monkeypatch.setattr(text_brain.genai, "Client", unexpected)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    ctx = SimpleNamespace(room=SimpleNamespace(name="offline", on=Mock()), connect=AsyncMock(),
                          add_shutdown_callback=shutdown.append)

    async def run():
        if reject:
            with pytest.raises(APIStatusError, match="403"):
                await agent.entrypoint(ctx)
            assert "fast_unreachable" in events and "agent_ready" not in events
            assert sum("stop" in c for c in calls) == 1
            await asyncio.wait_for(ready.wait(), 3)
            await asyncio.gather(*(close() for close in shutdown))
            return
        await agent.entrypoint(ctx)
        await asyncio.wait_for(ready.wait(), 3)
        await asyncio.gather(*(close() for close in shutdown))
        assert len(shutdown) == 2 and "text_model_ready" in events
        assert all(route.startswith("inference:") for route in events["agent_ready"]["routes"].values())
        brain, step = sorted(calls, key=lambda c: "stop" in c)
        assert step["stop"] == ["\n"] and step["max_tokens"] == 20 and step["temperature"] == 0
        assert step["messages"][1]["content"].startswith("Goal: Wait")
        image, after = step["messages"][2]["content"]
        assert image["image_url"]["url"].startswith("data:image/jpeg;base64,")
        assert after["text"] == "Next command:"
        assert brain["response_format"]["json_schema"]["schema"] == text_brain.schema(True)
        assert brain["reasoning_effort"] == "none" and brain["max_tokens"] == 1024

    asyncio.run(run())


def test_isolated_brain_hears_during_holo_warmup(monkeypatch):
    monkeypatch.setenv("SKY_BRAIN", "text")
    monkeypatch.setenv("SKY_INFERENCE", "brain")
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_KEY", "fake")
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_SECRET", "fake")
    monkeypatch.setattr(agent, "server_url", lambda: "https://dead.invalid")
    monkeypatch.setattr(agent, "EventLog", lambda path: Mock())
    monkeypatch.setattr(text_brain.InferenceFlash, "warm", AsyncMock())
    handlers = {}
    room = SimpleNamespace(name="offline", on=handlers.__setitem__, isconnected=lambda: False)
    ctx = SimpleNamespace(room=room, connect=AsyncMock(), add_shutdown_callback=Mock())
    heard = []

    async def warm(self):
        pub = SimpleNamespace(source=agent.rtc.TrackSource.SOURCE_MICROPHONE)
        handlers["track_subscribed"](object(), pub, SimpleNamespace(identity="user"))
        raise TimeoutError

    monkeypatch.setattr(agent.FastExecutor, "warm", warm)
    monkeypatch.setattr(agent.Controller, "listen", lambda ctrl, track: heard.append(ctrl.brain.model))
    asyncio.run(agent.entrypoint(ctx))
    assert len(heard) == 1 and heard[0].schema == text_brain.schema(False)
