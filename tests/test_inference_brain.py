"""Exercise real chat contexts and serialization with a scripted gateway, offline."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from livekit.agents import APIStatusError, llm

from sky import text_brain as brain
from tests.test_text_brain import Computer, Log

WAIT = '{"kind":"wait"}'
ACT = '{"kind":"act","lines":["click #1"]}'


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.delenv("SKY_TEXT_MODEL", raising=False)
    monkeypatch.setattr(brain.genai, "Client", lambda **kw: pytest.fail("direct client"))
    g = SimpleNamespace(calls=[], replies=[], clients=[], closed=[], exits=0, log=Log())

    class Client:
        def __init__(self, **opts):
            self.opts = opts
            g.clients.append(self)

        @asynccontextmanager
        async def chat(self, **kwargs):
            g.calls.append({**self.opts, **kwargs})
            reply = g.replies.pop(0)

            async def stream():
                for event in reply:
                    if isinstance(event, BaseException):
                        raise event
                    if isinstance(event, asyncio.Event):
                        await event.wait()
                    elif isinstance(event, str):
                        yield llm.ChatChunk(id="a", delta=llm.ChoiceDelta(content=event))
                    else:
                        yield event

            try:
                yield stream()
            finally:
                g.exits += 1

        async def aclose(self):
            g.closed.append(self)

    monkeypatch.setattr(brain.inference, "LLM", Client)
    return g


def test_start_warm_and_visual_decision(gateway, monkeypatch):
    g = gateway
    monkeypatch.setattr(brain, "IMAGE", "low")
    usage = llm.CompletionUsage(prompt_tokens=100, reasoning_tokens=7, completion_tokens=20, total_tokens=120)
    g.replies = [[WAIT], ["", ACT[:8], llm.ChatChunk(id="a"), ACT[8:], llm.ChatChunk(id="a", usage=usage)]]

    async def run():
        callbacks = []
        ctrl = SimpleNamespace(routes=SimpleNamespace(brain=True), fast=None, desktop=False, log=g.log,
                               ctx=SimpleNamespace(add_shutdown_callback=callbacks.append))
        model = await brain.start(ctrl, "user")
        assert ctrl.session.model is model
        await asyncio.sleep(0)
        assert g.log.kinds("text_model_ready")
        ctrl.desktop = True
        model.set_executor(True)
        assert await model("now", b"abc") == {**json.loads(ACT), "usage": [100, 7, 20]}
        await callbacks.pop()()

    asyncio.run(run())
    warm, visual = g.calls
    assert warm["chat_ctx"] is not visual["chat_ctx"]
    for call, on in [(warm, False), (visual, True)]:
        assert call["model"] == "google/gemini-2.5-flash"
        assert call["reasoning"] == "none"
        assert call["extra_kwargs"] == {"temperature": 0.2, "max_tokens": 1024}
        assert call["conn_options"].max_retry == 0 and call["conn_options"].timeout == 10
        assert call["response_format"] == {"type": "json_schema", "json_schema": {
            "name": "sky_decision", "schema": brain.schema(on)}}
        (system, user), _ = call["chat_ctx"].to_provider_format("openai")
        assert system == {"role": "system", "content": brain.system(on, on)}
        assert user["role"] == "user"
        if on:
            assert call["chat_ctx"].items[1].content[0] == "now"
            assert {"type": "text", "text": "now"} in user["content"]
            assert {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,YWJj",
                                                       "detail": "low"}} in user["content"]
        else:
            assert isinstance(user["content"], str)
    assert g.exits == 2 and g.clients == g.closed
    log = g.log.kinds("text_model_inference")[-1]
    assert 0 <= log["first_ms"] <= log["ms"] and log["usage"] == [100, 7, 20]


def rejected(message, status=400):
    return [APIStatusError(message, status_code=status)]


def test_look_uses_fresh_context_with_frame(gateway, monkeypatch):
    monkeypatch.setattr(brain, "IMAGE", "look")
    gateway.replies = [['{"kind":"look"}'], [WAIT]]
    ctrl = brain.TextController(None, gateway.log, None)
    ctrl.ctx = SimpleNamespace(room=SimpleNamespace(local_participant=Computer()))
    ctrl.pump = SimpleNamespace(latest=object(), latest_capture=1)
    b = brain.TextBrain(ctrl, brain.InferenceFlash(gateway.log, False), "user")
    b.jpeg = (1, b"abc")
    b.seq = 1
    asyncio.run(b._decide(1, "final"))
    first, second = [c["chat_ctx"].items for c in gateway.calls]
    assert len(first) == len(second) == 2
    assert len(first[1].content) == 1
    prompt, image = second[1].content
    assert prompt.endswith("The screenshot:") and image.inference_detail == "auto"
    assert gateway.log.kinds("brain_decision")[0]["path"] == "list_then_image"


def test_capability_order_cache_and_later_bad_request(gateway):
    g = gateway
    g.replies = [rejected("reasoning_effort"), rejected("unsupported json_schema", 422),
                 rejected("thinking"), [WAIT], [WAIT], rejected("invalid schema")]
    model = brain.InferenceFlash(g.log, False)

    async def run():
        await model.warm()
        await model("second")
        with pytest.raises(APIStatusError):
            await model("bad request")
        await model.aclose()

    asyncio.run(run())
    assert [(c["response_format"]["type"], c.get("reasoning")) for c in g.calls] == [
        ("json_schema", "none"), ("json_schema", None), ("json_object", "none"),
        ("json_object", None), ("json_object", None), ("json_object", None)]
    assert all(c["response_format"] == {"type": "json_object"} for c in g.calls[2:])
    assert len(g.clients) == 2 and g.clients == g.closed


@pytest.mark.parametrize("preferred", ["google/gemini-3.1-flash-lite", "gemini-3.1-flash-lite"])
def test_bounded_models(gateway, monkeypatch, preferred):
    g = gateway
    monkeypatch.setenv("SKY_TEXT_MODEL", preferred)
    model = brain.InferenceFlash(g.log, False)
    g.replies = [rejected("missing", 404)] + [rejected("unsupported response_format") for _ in range(4)] + [
        rejected("missing", 404)]
    with pytest.raises(APIStatusError):
        asyncio.run(model("prompt"))
    assert [c["model"] for c in g.calls] == ["google/gemini-3.1-flash-lite"] + [
        "google/gemini-2.5-flash"] * 4 + ["google/gemini-2.5-flash-lite"]
    assert len(g.log.kinds("text_model_refused")) == 2
    assert g.calls[0]["reasoning"] == "minimal"
    assert g.calls[1]["reasoning"] == "none"


@pytest.mark.parametrize("preferred", ["google/gemini-3.5-flash-lite", "gemini-3.1-pro", "gemini-2.5-flash-live"])
def test_unsupported_override(gateway, monkeypatch, preferred):
    monkeypatch.setenv("SKY_TEXT_MODEL", preferred)
    assert brain.InferenceFlash(gateway.log, True).names == [
        "google/gemini-2.5-flash", "google/gemini-3.1-flash-lite", "google/gemini-2.5-flash-lite"]


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500, 503])
def test_no_downgrade_on_request_or_service_error(gateway, status):
    gateway.replies = [rejected("invalid image" if status == 400 else "schema", status)]
    with pytest.raises(APIStatusError):
        asyncio.run(brain.InferenceFlash(gateway.log, True)("prompt"))
    assert gateway.exits == 1


@pytest.mark.parametrize("raw", [
    "", "I refuse", ACT[:-1], ACT + WAIT, "null", "{}", '{"kind":"no"}',
    '{"kind":"do","goal":"click something"}', '{"kind":"act","lines":"click #1"}',
    '{"kind":"act","lines":["click #1",42]}', '{"kind":"act","lines":["click #1","bad"]}',
    '{"kind":"act","lines":["click #1"],"goal":"other"}', '{"kind":"delegate"}',
    '{"kind":"say","style":"red"}', '{"kind":"show","items":[{"type":"circle"}]}',
])
def test_invalid_json_or_payload(gateway, raw):
    gateway.replies = [[raw]]
    with pytest.raises(ValueError):
        asyncio.run(brain.InferenceFlash(gateway.log, False)("prompt"))
    assert gateway.exits == 1


def test_object_fallback_still_validates_repeat(gateway):
    gateway.replies = [rejected("schema"), rejected("schema"), ['{"kind":"do","goal":"press enter","until_stopped":"no"}']]
    with pytest.raises(ValueError):
        asyncio.run(brain.InferenceFlash(gateway.log, True)("prompt"))


def test_one_deadline_including_fallback(gateway, monkeypatch):
    real_timeout = asyncio.timeout
    deadlines = []

    def timeout(seconds):
        deadlines.append(seconds)
        return real_timeout(0.03)

    monkeypatch.setattr(asyncio, "timeout", timeout)
    gateway.replies = [rejected("missing", 404), [ACT, asyncio.Event()]]
    with pytest.raises(TimeoutError):
        asyncio.run(brain.InferenceFlash(gateway.log, True)("prompt"))
    assert deadlines == [10] and gateway.exits == 2


@pytest.mark.parametrize("end", ["interrupt", "cancel", "disconnect", "invalid"])
def test_no_action_before_clean_current_completion(gateway, monkeypatch, end):
    g = gateway
    monkeypatch.setattr(brain, "IMAGE", "look")
    comp = Computer()
    ctrl = brain.TextController(None, g.log, None)
    ctrl.ctx = SimpleNamespace(room=SimpleNamespace(local_participant=comp))
    ctrl.pump = SimpleNamespace(latest=None, latest_capture=1)
    b = brain.TextBrain(ctrl, brain.InferenceFlash(g.log, True), "user")
    b.seq = 1
    gate = asyncio.Event()
    reply = [ACT, gate]
    if end == "disconnect":
        reply.append(APIStatusError("missing", status_code=404))
    elif end == "invalid":
        reply.append("garbage")
    g.replies = [reply]

    async def run():
        task = asyncio.create_task(b._decide(1, "final"))
        async with asyncio.timeout(1):
            while not g.calls:
                await asyncio.sleep(0)
        assert not task.done() and not comp.acts
        if end == "interrupt":
            b.interrupt()
        if end == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            gate.set()
            await task
        assert not b.slot and not comp.acts and not b.calls

    asyncio.run(run())
    assert len(g.calls) == g.exits == 1
