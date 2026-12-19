"""The computer: publishes the screen (and, in tests, a scripted mic) to a LiveKit room and
runs the agent's commands. It is the only side that may refuse a command: anything decided
on a frame older than the user's last input or stop is refused, because the screen the
model reasoned about may no longer exist, and anything that would submit, send, buy or delete
waits for the user's yes (protocol.py).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import queue
import secrets
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np
from livekit import api, rtc

from .backend import Frame, NeedsOK
from .log import EventLog
from .protocol import INSTANT_LINES, RPC_ACT, RPC_STATE, RPC_STOP, TOPIC_EVENTS, parse_line

SAMPLE_RATE = 48000
STALE_MARGIN = 0.05
FPS = 30
OK_TTL_S = 60


def token(identity: str, room: str) -> str:
    return (
        api.AccessToken(os.environ.get("LIVEKIT_API_KEY", "devkey"), os.environ.get("LIVEKIT_API_SECRET", "secret"))
        .with_identity(identity)
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )


def synth(text: str, voice: str = "Samantha") -> np.ndarray:
    path = Path(tempfile.mkdtemp()) / "u.wav"
    subprocess.run(
        ["say", "-v", voice, "--file-format=WAVE", f"--data-format=LEI16@{SAMPLE_RATE}", "-o", str(path), text],
        check=True,
    )
    with wave.open(str(path)) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() > 1:
            pcm = pcm.reshape(-1, w.getnchannels())[:, 0].copy()
    return pcm


class Computer:
    def __init__(self, backend, room_name: str, log: EventLog) -> None:
        self.backend = backend
        self.room_name = room_name
        self.log = log
        self.room = rtc.Room()
        self.last_input_ts = 0.0
        self.stop_ts = 0.0
        self.lock = asyncio.Lock()
        self.running: asyncio.Task | None = None
        self.frames = 0
        self._last_push = 0.0
        self._pending: Frame | None = None
        self.mic: rtc.AudioSource | None = None
        self._oks: dict[str, dict] = {}  # ok_id -> the lines and the one risky step the user is asked about

    async def start(self, url: str, with_mic: bool) -> None:
        await self.room.connect(url, token("computer", self.room_name))
        self.video = rtc.VideoSource(1280, 840)
        track = rtc.LocalVideoTrack.create_video_track("screen", self.video)
        opts = rtc.TrackPublishOptions(
            source=rtc.TrackSource.SOURCE_SCREENSHARE,
            # The encoder silently drops frames that come faster than max_framerate, and the dropped
            # one is often the screen's new state, which then waits for the 1 s heartbeat.
            video_encoding=rtc.VideoEncoding(max_bitrate=10_000_000, max_framerate=FPS),
            simulcast=False,
        )
        # Each frame carries its capture time, so the agent can say exactly which screen a
        # command was decided on.
        opts.frame_metadata_features.append(rtc.FrameMetadataFeature.FMF_USER_TIMESTAMP)
        await self.room.local_participant.publish_track(track, opts)
        if with_mic:
            # The mic runs on its own thread and loop: screen work on the main loop stalled it by
            # up to 350 ms on a busy Mac, cutting gaps into the test speech ("web r t").
            self._mic_thread_loop = asyncio.new_event_loop()
            threading.Thread(target=self._mic_thread_loop.run_forever, daemon=True).start()
            self.mic = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=100, loop=self._mic_thread_loop)
            mic = rtc.LocalAudioTrack.create_audio_track("mic", self.mic)
            await self.room.local_participant.publish_track(
                mic, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
            )
            self._utterances: queue.SimpleQueue[np.ndarray] = queue.SimpleQueue()
            self._main_loop = asyncio.get_running_loop()
            self._mic_task = asyncio.run_coroutine_threadsafe(self._mic_loop(), self._mic_thread_loop)

        lp = self.room.local_participant
        lp.register_rpc_method(RPC_ACT, self._agent_only(self._rpc_act))
        # Anyone in the room may stop: stopping can only make things safer, and the page's STOP
        # button must work even when the agent is stuck.
        lp.register_rpc_method(RPC_STOP, self._rpc_stop)
        lp.register_rpc_method(RPC_STATE, self._agent_only(self._rpc_state))
        await self.backend.start(self._on_frame, self._on_user_input)
        self.log("client_ready", room=self.room_name)

    async def _on_frame(self, f: Frame) -> None:
        # Two frames closer than 1/FPS also make the encoder drop the second, the newest state of
        # the screen (a button that just appeared waited for the 1 s heartbeat). Hold it for the
        # next slot instead, replaced by any newer frame meanwhile.
        wait = self._last_push + 1 / FPS - time.time()
        if wait <= 0 and self._pending is None:
            return self._push(f)
        if self._pending is None:
            asyncio.get_running_loop().call_later(max(wait, 0), self._flush)
        self._pending = f

    def _flush(self) -> None:
        f, self._pending = self._pending, None
        self._push(f)

    def _push(self, f: Frame) -> None:
        self._last_push = time.time()
        img = f.image.convert("RGBA")
        self.frame_size = img.size
        self.video.capture_frame(rtc.VideoFrame(img.width, img.height, rtc.VideoBufferType.RGBA, img.tobytes()),
                                 metadata=rtc.FrameMetadata(user_timestamp=int(f.capture_ts * 1e6)))
        self.frames += 1

    async def _on_user_input(self, kind: str, ts: float) -> None:
        self.last_input_ts = max(self.last_input_ts, ts)
        if kind == "stop":
            self.stop_ts = max(self.stop_ts, ts)
            if self.running:
                self.running.cancel()
        self.log("user_" + kind, at=ts, what=getattr(self.backend, "last_input_what", ""))
        await self.room.local_participant.publish_data(
            json.dumps({"type": "stop" if kind == "stop" else "user_input", "ts": ts}),
            reliable=True, topic=TOPIC_EVENTS,
        )

    def _refusal(self, frame_ts: float) -> str | None:
        if self.stop_ts and frame_ts < self.stop_ts + STALE_MARGIN:
            return f"stopped by the user {time.time() - self.stop_ts:.1f}s ago; wait for a new request"
        if self.last_input_ts and frame_ts < self.last_input_ts + STALE_MARGIN:
            return "the user took over the mouse/keyboard after the frame you saw; look again before acting"
        return None

    def _agent_only(self, handler):
        # Anyone with a token for the room could otherwise drive this computer.
        async def checked(data: rtc.RpcInvocationData) -> str:
            if not data.caller_identity.startswith("agent"):
                self.log("rpc_refused", method=data.method, caller=data.caller_identity)
                raise rtc.RpcError(rtc.RpcError.ErrorCode.APPLICATION_ERROR, "only the agent may call this")
            return await handler(data)
        return checked

    def _approval(self, ok_id: str | None, lines: list[str]) -> dict | None:
        ok = self._oks.pop(ok_id, None) if ok_id else None
        if ok and ok["lines"] == lines and time.time() < ok["until"]:
            return ok
        if ok_id:
            self.log("ok_refused", ok_id=ok_id, known=bool(ok))
        return None

    async def _rpc_act(self, data: rtc.RpcInvocationData) -> str:
        recv = time.time()
        req = json.loads(data.payload)
        cid, frame_ts, lines = req["cmd_id"], req.get("frame_ts", recv), req["lines"]
        self.log("cmd_recv", cmd_id=cid, lines=lines, source=req.get("source"), frame_ts=frame_ts,
                 ready_ts=req.get("ready_ts"), ok_id=req.get("ok_id"))
        results: list[str] = []
        reply: dict = {}
        ok = self._approval(req.get("ok_id"), lines)
        async with self.lock:
            start = time.time()
            status = "ok"
            if req.get("source") == "instant" and not set(lines) <= INSTANT_LINES:
                status = "error"
                results.append("not run: a spoken instant command may only scroll, page up or down, or go back or forward")
                self.log("cmd_refused", cmd_id=cid, reason="not an instant line")
                lines = []
            for i, line in enumerate(lines):
                if reason := self._refusal(frame_ts):
                    status = "nack"
                    results.append(f"not run: {reason}")
                    self.log("cmd_nack", cmd_id=cid, line=line, reason=reason)
                    break
                try:
                    t0 = time.time()
                    cmd = parse_line(line)
                    if cmd.x is not None:  # the model speaks 0-1000; backends take frame pixels
                        w, h = self.frame_size
                        cmd.x, cmd.y = cmd.x / 1000 * w, cmd.y / 1000 * h
                    allow = ok["ask"] if ok and ok["i"] == i else None
                    self.running = asyncio.create_task(self.backend.execute(cmd, allow))
                    await asyncio.wait([self.running])
                    if self.running.cancelled():  # a stop arrived mid-line, e.g. during a page load
                        status = "nack"
                        results.append("stopped by the user in the middle of this line")
                        self.log("action", cmd_id=cid, i=i, line=line, start=t0, end=time.time(), result="stopped")
                        break
                    res = self.running.result()
                    self.log("action", cmd_id=cid, i=i, line=line, start=t0, end=time.time(), result=res,
                             allowed=allow)
                    results.append(res)
                except NeedsOK as e:
                    status, ask, ok_id = "needs_ok", str(e), secrets.token_hex(4)
                    now = time.time()
                    self._oks = {k: v for k, v in self._oks.items() if v["until"] > now}
                    self._oks[ok_id] = {"lines": lines, "i": i, "ask": ask, "until": now + OK_TTL_S}
                    reply = {"ok_id": ok_id, "ask": ask}
                    results.append(f"needs the user's OK: {ask}")
                    self.log("cmd_needs_ok", cmd_id=cid, i=i, line=line, ok_id=ok_id, ask=ask)
                    break
                except Exception as e:
                    status = "error"
                    results.append(f"failed: {e}")
                    self.log("action_error", cmd_id=cid, i=i, line=line, error=str(e))
                    break
            end = time.time()
        timing = {
            "capture_to_ready_ms": round(1000 * (req.get("ready_ts", recv) - frame_ts)),
            "ready_to_start_ms": round(1000 * (start - req.get("ready_ts", recv))),
            "execution_ms": round(1000 * (end - start)),
        }
        # Frames from here on show the page a command loaded; without it the agent guesses a settle time.
        shown = getattr(self.backend, "shown_at", 0.0)
        shown_ts = shown if shown >= start else None
        self.log("cmd_done", cmd_id=cid, status=status, timing=timing, shown_ts=shown_ts)
        if status not in ("nack", "needs_ok"):  # a refused or stopped command is not an action to time
            await self.room.local_participant.publish_data(json.dumps({
                "type": "timing", "cmd_id": cid, "source": req.get("source"), "lines": req["lines"], **timing,
                "screen_to_action_ms": round(1000 * (start - frame_ts))}), reliable=True, topic=TOPIC_EVENTS)
        return json.dumps({"cmd_id": cid, "status": status, **reply, "results": results, "timing": timing,
                           "shown_ts": shown_ts})

    async def _rpc_stop(self, data: rtc.RpcInvocationData) -> str:
        self.stop_ts = time.time()
        if self.running:
            self.running.cancel()
        self.log("stop_rpc", reason=data.payload)
        return "stopped"

    async def _rpc_state(self, data: rtc.RpcInvocationData) -> str:
        return json.dumps(await self.state())

    async def state(self) -> dict:
        for _ in range(20):
            try:
                return await self.backend.state()
            except Exception:  # page mid-navigation
                await asyncio.sleep(0.2)
        return await self.backend.state()

    async def _mic_loop(self) -> None:
        # Real-time paced 10 ms frames: silence unless an utterance is queued.
        n = SAMPLE_RATE // 100
        silence = np.zeros(n, dtype=np.int16)
        pending: np.ndarray | None = None
        t_next = time.perf_counter()
        while True:
            if pending is None and not self._utterances.empty():
                pending = self._utterances.get()
                self.log("speech_start")
            if pending is not None:
                chunk, pending = pending[:n], pending[n:]
                if len(chunk) < n:
                    chunk = np.concatenate([chunk, silence[: n - len(chunk)]])
                if not len(pending):
                    pending = None
                    self.log("speech_end")
                    asyncio.run_coroutine_threadsafe(self.room.local_participant.publish_data(
                        json.dumps({"type": "speech_end", "ts": time.time()}), reliable=True, topic=TOPIC_EVENTS),
                        self._main_loop)
            else:
                chunk = silence
            await self.mic.capture_frame(rtc.AudioFrame(chunk.tobytes(), SAMPLE_RATE, 1, n))
            t_next += 0.01
            await asyncio.sleep(max(0.0, t_next - time.perf_counter()))

    async def say(self, text: str) -> float:
        pcm = await asyncio.to_thread(synth, text)
        self.log("say", text=text, seconds=len(pcm) / SAMPLE_RATE)
        self._utterances.put(pcm)
        return len(pcm) / SAMPLE_RATE

    async def close(self) -> None:
        if self.mic:
            self._mic_task.cancel()
            self._mic_thread_loop.call_soon_threadsafe(self._mic_thread_loop.stop)
        await self.backend.close()
        await self.room.disconnect()


def make_backend(args):
    if args.backend == "browser":
        from .browser import BrowserBackend

        return BrowserBackend(headless=args.headless, start_url=args.start_url, record_dir=args.record_dir)
    from .desktop import DesktopBackend

    return DesktopBackend()


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["browser", "desktop"], default="browser")
    ap.add_argument("--room", default="skydive")
    ap.add_argument("--url", default=os.environ.get("LIVEKIT_URL", "ws://localhost:7880"))
    ap.add_argument("--start-url", default="https://www.google.com")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--record-dir")
    ap.add_argument("--log")
    args = ap.parse_args()
    computer = Computer(make_backend(args), args.room, EventLog(args.log))
    await computer.start(args.url, with_mic=False)
    print(f"computer ready in room {args.room!r}; Ctrl-C to quit", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await computer.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
