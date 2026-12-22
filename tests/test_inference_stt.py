import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from livekit import rtc

from sky import agent
from sky.routes import Routes


def test_direct_flush_sends_tail_before_each_finalize():
    async def run():
        writes = []
        finished = asyncio.Event()

        async def send(text):
            if json.loads(text)["type"] == "Finalize":
                writes.append("Finalize")
                if writes.count("Finalize") == 2:
                    finished.set()

        async def receive(*args, **kwargs):
            await asyncio.Future()

        ws = SimpleNamespace(send_str=send, send_bytes=AsyncMock(side_effect=writes.append),
                             receive=receive, close=AsyncMock(), closed=False, _response=SimpleNamespace(headers={}))
        session = SimpleNamespace(ws_connect=AsyncMock(return_value=ws), closed=False)
        model = agent.deepgram.STT(api_key="fake", model="nova-3", http_session=session, sample_rate=16000)
        async with model.stream() as stream:
            for value in (1, 2):
                stream.push_frame(rtc.AudioFrame(bytes([value]) * 320, 16000, 1, 160))
                stream.flush()
            await asyncio.wait_for(finished.wait(), 2)
        await model.aclose()
        session.ws_connect.assert_awaited_once()
        assert writes == [b"\1" * 320, "Finalize", b"\2" * 320, "Finalize"]

    asyncio.run(run())


def test_nova_finalize_drains_each_tail_on_one_socket():
    async def run():
        writes = []
        finished = asyncio.Event()

        async def send(text):
            writes.append(json.loads(text))
            if len(writes) == 5:
                finished.set()

        async def receive(*args, **kwargs):
            await asyncio.Future()

        ws = SimpleNamespace(send_str=send, receive=receive, close=AsyncMock(), closed=False)
        session = SimpleNamespace(ws_connect=AsyncMock(return_value=ws), closed=False)
        model = agent.inference_stt(api_key="fake", api_secret="x" * 32, http_session=session)
        async with model.stream() as stream:
            for value in (1, 2):
                stream.push_frame(rtc.AudioFrame(bytes([value]) * 320, 16000, 1, 160))
                agent.finalize_inference_stt(stream)
            await asyncio.wait_for(finished.wait(), 2)
        await model.aclose()
        session.ws_connect.assert_awaited_once()
        assert [w["type"] for w in writes if w["type"] != "session.close"] == [
            "session.create", "input_audio", "session.finalize", "input_audio", "session.finalize"]
        assert [base64.b64decode(w["audio"]) for w in writes if w["type"] == "input_audio"] == [
            b"\1" * 320, b"\2" * 320]
        assert writes[0]["settings"]["extra"].items() >= {
            "interim_results": True, "endpointing": 100, "punctuate": True,
            "smart_format": False, "filler_words": True,
        }.items()

    asyncio.run(run())


def test_nova_finalizes_on_quiet_and_vad_across_turns(monkeypatch):
    async def run():
        ctrl = agent.Controller(None, Mock(), None)
        ctrl.routes = Routes(stt=True)
        ctrl.turn_detector = False
        ctrl.on_transcript = AsyncMock()
        quiet = asyncio.Event()
        end = asyncio.Event()
        now = [10.]
        monkeypatch.setattr(agent, "time", SimpleNamespace(time=lambda: now[0]))

        async def frames():
            for level in [2000, 0, 0, 2000, 1500]:
                now[0] += .12
                yield SimpleNamespace(frame=SimpleNamespace(data=level.to_bytes(2, "little")))
            quiet.set()

        async def events():
            await quiet.wait()
            yield SimpleNamespace(type=agent.vad_events.VADEventType.END_OF_SPEECH, speech_duration=.2)
            end.set()

        async def words():
            t = agent.stt.SpeechEventType
            yield SimpleNamespace(type=t.FINAL_TRANSCRIPT, alternatives=[SimpleNamespace(text="left")])
            await end.wait()
            yield SimpleNamespace(type=t.END_OF_SPEECH)
            yield SimpleNamespace(type=t.FINAL_TRANSCRIPT, alternatives=[])
            yield SimpleNamespace(type=t.INTERIM_TRANSCRIPT, alternatives=[SimpleNamespace(text="ri")])
            yield SimpleNamespace(type=t.FINAL_TRANSCRIPT, alternatives=[SimpleNamespace(text="right")])

        class Feed:
            def __init__(self, items):
                self.items = items
                self.push_frame, self.flush, self.aclose = Mock(), Mock(), AsyncMock()

            def __aiter__(self):
                return self.items()

        stream, vad = Feed(words), Feed(events)
        stream._input_ch = Mock()
        monkeypatch.setattr(agent.rtc.AudioStream, "from_track", lambda **kw: Feed(frames))
        monkeypatch.setattr(agent.silero.VAD, "load", lambda **kw: Mock(stream=lambda: vad))
        monkeypatch.setattr(agent, "inference_stt", lambda: Mock(stream=lambda: stream, aclose=AsyncMock()))
        await asyncio.wait_for(agent._instant_stt(ctrl, object()), 2)
        stream.flush.assert_not_called()
        assert [c.args[0].message for c in stream._input_ch.send_nowait.call_args_list] == [
            {"type": "session.finalize"}] * 2
        assert ctrl.final_at >= ctrl.interim_at >= ctrl.flushed_at > 0
        assert [c.args for c in ctrl.on_transcript.await_args_list] == [("left", True), ("ri", False), ("right", True)]
        assert stream.push_frame.call_count == 5

    asyncio.run(run())
