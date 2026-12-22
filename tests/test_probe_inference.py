import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from tests import probe_inference as probe


def test_probe_compares_same_inputs_and_keeps_failed_rows(monkeypatch, capsys):
    calls = []

    class Model:
        def __init__(self, log, executor):
            self.log = log
            self.names = ["flash"]
            self.client = SimpleNamespace(aio=SimpleNamespace(aclose=AsyncMock()))
            self.schema = probe.brain.schema(executor)
            self.warm = self.aclose = AsyncMock()

        async def __call__(self, prompt, jpeg):
            calls.append((prompt, jpeg))
            self.log("text_model_inference", first_ms=3)
            return {"kind": "act", "lines": ["click #1"], "usage": [1, 0, len(calls)]}

    async def predict(client, jpeg, goal, history):
        assert (jpeg, goal, history) == (b"frame", "go", [])
        if client.model == probe.CANDIDATES[0]:
            raise TimeoutError
        return probe.fast.Step("press tab", "press tab", 1, 1.1, 1.2)

    monkeypatch.setattr(probe.brain, "Flash", Model)
    monkeypatch.setattr(probe.brain, "InferenceFlash", Model)
    monkeypatch.setattr(probe.inference, "LLM", lambda model: SimpleNamespace(model=model, aclose=AsyncMock()))
    monkeypatch.setattr(probe.fast, "inference_step", predict)
    logged = dict(line="press tab", jpeg_ready=1, first=1.2, reply=1.3)
    asyncio.run(probe.compare([("A", "read", b"image")], [("B", "go", b"frame", logged)]))
    assert calls == [("read", b"image")] * 2
    table = capsys.readouterr().out
    assert "TimeoutError" in table and "Holo (log)" in table
    assert table.count("yes") == 4
    assert all(name in table for name in probe.CANDIDATES)


def test_second_turn_ignores_late_first_final(monkeypatch, capsys):
    class Stream:
        def __init__(self):
            self.queue = asyncio.Queue()
            self.sent = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def push_frame(self, frame):
            self.sent += 1
            if self.sent in (2, 103):
                self.queue.put_nowait(SimpleNamespace(type=probe.stt.SpeechEventType.FINAL_TRANSCRIPT,
                                                       alternatives=[SimpleNamespace(end_time=.02, text="one")]))

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.queue.get()

    stream = Stream()
    finalized = []
    monkeypatch.setattr(probe.agent, "finalize_inference_stt", lambda s: finalized.append(s.sent))
    model = SimpleNamespace(stream=lambda **kw: stream, aclose=AsyncMock())
    monkeypatch.setattr(probe.agent, "inference_stt", lambda: model)
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _: sleep(0))
    asyncio.run(probe.speech([("one", bytes(640)), ("two", bytes(640))]))
    first, second = capsys.readouterr().out.splitlines()
    assert "yes" in first and "missing" in second
    assert stream.sent == 202
    assert finalized == [6, 107]
