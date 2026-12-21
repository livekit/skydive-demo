"""The computer: publishes the screen (and, in tests, a scripted mic) to a LiveKit room and
runs the agent's commands. It is the only side that may refuse a command: anything decided
on a frame older than the user's last input or stop is refused, because the screen the
model reasoned about may no longer exist, and anything that would submit, send, buy or delete
waits for the user's yes (protocol.py).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import queue
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections import deque
from pathlib import Path

import aiohttp
import numpy as np
from livekit import api, rtc

from . import marks
from .backend import Frame, NeedsOK
from .fast import read, server_url
from .log import EventLog
from .protocol import (INSTANT_LINES, RPC_ACT, RPC_ELEMENTS, RPC_HOLD, RPC_SHOW, RPC_STATE, RPC_STOP, TOPIC_EVENTS, Command,
                       expand, parse_line)

SAMPLE_RATE = 48000
STALE_MARGIN = 0.05
HOLD_S = 3.0  # a hold the agent never lifts (it died mid-sentence) lapses by itself
FPS = 30
OK_TTL_S = 60
OK_KEEP_S = 1800  # a spent or late ok_id is still known, so the lines it covered never run again unasked
# A click by coordinates is refused when the screen within SPOT px of the point changed after the frame
# it was decided on: SPOT_SHARE of the pixels moved by over SPOT_DIFF (0-255). A T7s link, checkbox
# or toast going away moves most of them; a blinking caret about 1 in 8. SPOT stays inside the agent's
# own cursor ring (radius 11-14 px, sky/browser.py), which a click at the same point leaves behind.
SPOT = 8
SPOT_DIFF = 32
SPOT_SHARE = 0.2
FRAMES_KEEP_S = 5.0  # the model decides on frames up to a few seconds old
ASKED_PAINT_S = 0.3
# An element list is cut here, in the backend's order: each element costs the models ~12 tokens.
MAX_LISTED = 60
# A listed element keeps its id while its middle stays within this many frame pixels.
SAME_PLACE_PX = 4
# Where accessibility cannot say which element a click lands on, one this close to a held click is that click.
HELD_PX = 12
# An icon with no name is read from this many frame pixels around the click, each way, shown to the model twice as big.
ICON_PX = 48


def middle(box: tuple) -> tuple[float, float]:
    x, y, w, h = box
    return x + w / 2, y + h / 2


class AskAgain(Exception):
    """The user's yes came, but nothing may run on it now: they are asked again, and their next yes counts."""


def token(identity: str, room: str, attributes: dict[str, str] | None = None) -> str:
    return (
        api.AccessToken(os.environ.get("LIVEKIT_API_KEY", "devkey"), os.environ.get("LIVEKIT_API_SECRET", "secret"))
        .with_identity(identity)
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .with_attributes(attributes or {})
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
        self.hold_until = 0.0
        self.lock = asyncio.Lock()
        self.running: asyncio.Task | None = None
        self.frames = 0
        self._last_push = 0.0
        self._pending: Frame | None = None
        self.mic: rtc.AudioSource | None = None
        # ok_id -> the lines, the held one (i; those before it already ran) and what the user is asked
        self._oks: dict[str, dict] = {}
        self._latest: Frame | None = None
        self._sent: deque[tuple[float, np.ndarray]] = deque()  # (capture ts, half-size grey) of frames sent
        self._listed: dict[int, dict] = {}  # id -> the element as last listed (role, name, box, node)
        self._ids: dict[tuple, list[int]] = {}  # (role, name, node) -> the ids it was listed under
        self._http: aiohttp.ClientSession | None = None
        self.overlay: subprocess.Popen | None = None
        self.board = marks.Board()  # what Sky drew on the screen, and its line
        backend.read_icon, backend.held = self.read_icon, self.held

    async def start(self, url: str, with_mic: bool) -> None:
        await self.room.connect(url, token("computer", self.room_name, {"backend": self.backend.kind}))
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
        lp.register_rpc_method(RPC_HOLD, self._agent_only(self._rpc_hold))
        lp.register_rpc_method(RPC_STATE, self._agent_only(self._rpc_state))
        lp.register_rpc_method(RPC_ELEMENTS, self._agent_only(self._rpc_elements))
        lp.register_rpc_method(RPC_SHOW, self._agent_only(self._rpc_show))
        if self.backend.kind == "desktop" and os.environ.get("SKY_OVERLAY", "1") == "1":
            # On the desktop the voice page's tab hides behind what Sky opens: its lines float over everything instead.
            self.overlay = subprocess.Popen([sys.executable, "-m", "sky.overlay", str(self.backend.display_id)],
                                            stdin=subprocess.PIPE, bufsize=0, cwd=Path(__file__).parent.parent)
            self.backend.hide_pid = self.overlay.pid
        self.room.register_text_stream_handler("lk.transcription", self._on_transcript)
        await self.backend.start(self._on_frame, self._on_user_input)
        self.log("client_ready", room=self.room_name)

    async def _on_frame(self, f: Frame) -> None:
        # Two frames closer than 1/FPS also make the encoder drop the second, the newest state of
        # the screen (a button that just appeared waited for the 1 s heartbeat). Hold it for the
        # next slot instead, replaced by any newer frame meanwhile.
        self._latest = f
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
        self._remember(f)

    def _remember(self, f: Frame) -> None:
        """Keeps what each frame sent showed, to tell later whether a click's spot still looks the same."""
        self._sent.append((f.capture_ts, np.asarray(f.image.convert("L").reduce(2))))
        while self._sent[0][0] < f.capture_ts - FRAMES_KEEP_S:
            self._sent.popleft()

    def _box(self, x: float, y: float) -> tuple[int, int, int, int]:
        """Rows and columns around (x, y), frame pixels, in the half-size frames."""
        c, r = int(x) // 2, int(y) // 2
        w, h = self._latest.image.size
        return max(r - SPOT // 2, 0), min(r + SPOT // 2, h // 2), max(c - SPOT // 2, 0), min(c + SPOT // 2, w // 2)

    def _now_at(self, box: tuple[int, int, int, int]) -> np.ndarray:
        r0, r1, c0, c1 = box
        return np.asarray(self._latest.image.crop((2 * c0, 2 * r0, 2 * c1, 2 * r1)).convert("L").reduce(2))

    @staticmethod
    def _differs(now: np.ndarray, before: np.ndarray) -> bool:
        return now.shape != before.shape or (
            bool(now.size) and (np.abs(now.astype(np.int16) - before) > SPOT_DIFF).mean() > SPOT_SHARE)

    def _spot_changed(self, x: float, y: float, frame_ts: float) -> bool:
        """Whether the screen around (x, y), in frame pixels, changed between the frame sent at frame_ts
        (the one a command was decided on) and the newest one. A frame too old to compare counts as changed."""
        seen = next((small for ts, small in reversed(self._sent) if ts <= frame_ts + 1e-3), None)
        if seen is None or self._latest is None:
            return True
        r0, r1, c0, c1 = box = self._box(x, y)
        return self._differs(self._now_at(box), seen[r0:r1, c0:c1])

    def _keep_spot(self, ok: dict) -> None:
        """What the user sees at the held click's point while asked: now, and again once the hold's own
        pointer move (a hover effect) has painted."""
        def grab() -> None:
            box = self._box(*ok["xy"])
            ok["spot"] = (box, self._now_at(box))
        grab()
        asyncio.get_running_loop().call_later(ASKED_PAINT_S, grab)

    async def _on_user_input(self, kind: str, ts: float) -> None:
        self.last_input_ts = max(self.last_input_ts, ts)
        if kind == "stop":
            self.stop_ts = max(self.stop_ts, ts)
            if self.running:
                self.running.cancel()
        self.log("user_" + kind, at=ts, what=getattr(self.backend, "last_input_what", ""))
        if kind == "stop":
            self.show("status", "stopped")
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
        # Anyone with a token for the room could otherwise drive this computer. LiveKit names agent
        # jobs "agent-AJ_..."; the tests and probes use "agent-<name>".
        async def checked(data: rtc.RpcInvocationData) -> str:
            if not data.caller_identity.startswith("agent-"):
                self.log("rpc_refused", method=data.method, caller=data.caller_identity)
                raise rtc.RpcError(rtc.RpcError.ErrorCode.APPLICATION_ERROR, "only the agent may call this")
            return await handler(data)
        return checked

    def _approval(self, ok_id: str | None, lines: list[str]) -> dict | None:
        """The held step a resend with an ok_id refers to. Its lines before the held one already ran;
        "valid" says whether the user's yes still covers the held one."""
        ok = self._oks.get(ok_id) if ok_id else None
        if not ok or ok["lines"] != lines:
            if ok_id:
                self.log("ok_refused", ok_id=ok_id, known=bool(ok))
            return None
        ok["valid"] = not ok["spent"] and time.time() < ok["until"]
        if not ok["valid"]:
            self.log("ok_refused", ok_id=ok_id, known=True, spent=ok["spent"])
        return ok

    def _from_the_top(self, lines: list[str]) -> list[str]:
        """Typing into a text area clicked by #id starts at its top: the click lands at its middle, which on Roy's Gmail
        (12-21) was below his signature, so the body went after it."""
        out = []
        for line, after in zip(lines, lines[1:] + [""]):
            out.append(line)
            if (m := re.fullmatch(r"click #(\d+)", line.strip())) and after.startswith("type ") \
                    and self._listed.get(int(m[1]), {}).get("multiline"):
                out.append("press cmd+up")
        return out

    async def _rpc_act(self, data: rtc.RpcInvocationData) -> str:
        recv = time.time()
        req = json.loads(data.payload)
        cid, frame_ts, lines = req["cmd_id"], req.get("frame_ts", recv), self._from_the_top(expand(req["lines"]))
        self.log("cmd_recv", cmd_id=cid, lines=lines, source=req.get("source"), frame_ts=frame_ts,
                 ready_ts=req.get("ready_ts"), ok_id=req.get("ok_id"))
        results: list[str] = []
        reply: dict = {}
        async with self.lock:
            self.backend.clicked_at = None
            await self._clear_held()  # the next command answers or replaces the held step
            ok = self._approval(req.get("ok_id"), lines)
            start = time.time()
            status = "ok"
            if req.get("source") == "instant" and not set(lines) <= INSTANT_LINES:
                status = "error"
                results.append("not run: a spoken instant command may only scroll, page up or down, or go back or forward")
                self.log("cmd_refused", cmd_id=cid, reason="not an instant line")
                lines = []
            # On the user's yes only the held line and those after it run: the ones before it ran when
            # it was held (a replay unticked a checkbox and sent "hello Bobhello Bob").
            for i, line in enumerate(lines[ok["i"]:] if ok else lines, ok["i"] if ok else 0):
                approved = bool(ok) and i == ok["i"]
                held = req.get("source") != "instant" and time.time() < self.hold_until
                # The yes came after the user was asked, so only what they did after that counts against it.
                reason = "held while the user speaks; wait for their words" if held else \
                    self._refusal(ok["at"] if approved else frame_ts)
                again = approved and ok["valid"] and reason and not reason.startswith("stopped")
                if reason and not again:
                    status = "nack"
                    results.append(f"not run: {reason}")
                    self.log("cmd_nack", cmd_id=cid, line=line, reason=reason)
                    break
                spot: dict = {}
                try:
                    t0 = time.time()
                    if again:
                        raise AskAgain("held while the user speaks; ask them again once they are done" if held
                                       else "the user used the mouse or keyboard after being asked; ask them again")
                    cmd = parse_line(line)
                    if cmd.quoted and any(e["name"] == cmd.quoted for e in await self.backend.elements()):
                        cmd = Command(cmd.verb, target=cmd.quoted)
                    cmd.source, cmd.frame_ts = req.get("source"), frame_ts
                    if cmd.x is not None:  # the model speaks 0-1000; backends take frame pixels
                        w, h = self.frame_size
                        cmd.x, cmd.y = cmd.x / 1000 * w, cmd.y / 1000 * h
                    if cmd.x2 is not None:  # where a drag lets go
                        w, h = self.frame_size
                        cmd.x2, cmd.y2 = cmd.x2 / 1000 * w, cmd.y2 / 1000 * h
                    if cmd.ref is not None:  # its middle, as a click by point, which must still hit it
                        if (el := self._listed.get(cmd.ref)) is None:
                            raise ValueError(f"nothing clicked: no list had #{cmd.ref}; use an id from the newest list")
                        (cmd.x, cmd.y), cmd.expect = middle(el["box"]), {k: el.get(k) for k in ("role", "name", "node", "unique")}
                        # The list shows the screen as it was when it was made, newer than the frame the model had
                        # (an act's result lists the screen its clicks made): nothing there may change after that.
                        cmd.frame_ts = max(frame_ts, el["at"])
                    if approved and not ok["valid"]:  # an ok_id spent or too late: the held line waits for a new yes
                        e = NeedsOK(ok["ask"])
                        e.allow, e.why = ok["allow"], "that yes was already used or came too late; ask them again"
                        raise e
                    allow = ok["allow"] if approved else None
                    if cmd.x is not None:
                        g0 = time.perf_counter()
                        moved = self._differs(self._now_at(ok["spot"][0]), ok["spot"][1]) if approved \
                            else self._spot_changed(cmd.x, cmd.y, cmd.frame_ts)
                        spot = {"spot_ms": round(1000 * (time.perf_counter() - g0), 2)}
                        if moved and approved:
                            raise AskAgain("the screen at that spot changed since the user was asked; ask them again")
                        if moved:
                            raise ValueError(f"nothing clicked: the screen at ({cmd.x:.0f}, {cmd.y:.0f}) changed after the "
                                             "frame this was decided on (or that frame is too old to tell); look again")
                    if approved:  # and so is the same step held again from another command
                        for o in self._oks.values():
                            o["spent"] |= o is ok or (ok["target"] is not None and o["target"] == ok["target"])
                    self.show("status", "working")
                    self.running = asyncio.create_task(self.backend.execute(cmd, allow))
                    await asyncio.wait([self.running])
                    if self.running.cancelled():  # a stop arrived mid-line, e.g. during a page load
                        status = "nack"
                        results.append("stopped by the user in the middle of this line")
                        self.log("action", cmd_id=cid, i=i, line=line, start=t0, end=time.time(), result="stopped")
                        break
                    res = self.running.result()
                    self.log("action", cmd_id=cid, i=i, line=line, start=t0, end=time.time(), result=res,
                             allowed=allow, **spot)
                    results.append(res)
                    rest = lines[i + 1:]
                    if cmd.verb == "type" and rest[:1] != ["press enter"] and (field := await self.backend.suggests()):
                        # The next line would land on its suggestions, not where it was meant (Roy's Gmail, 12-21: a Tab
                        # took Neil's suggestion and left the cursor in To, so the subject was typed there); told nothing,
                        # the model waited with the suggestions open (E1).
                        results.append(f'"{field}" suggests as you type: press enter to take the first suggestion or click one '
                                       'by its #id. The cursor stays in it, so type into the other fields by their #id'
                                       + ("; the lines after this one were not run" if rest else ""))
                        break
                except AskAgain as e:  # nothing ran, and the user's next yes to the same question still counts
                    status, now = "needs_ok", time.time()
                    ok.update(at=now, until=now + OK_TTL_S)
                    if ok["xy"]:
                        self._keep_spot(ok)
                    reply = {"ok_id": req["ok_id"], "ask": ok["ask"]}
                    results += [f"nothing ran: {e}", f"needs the user's OK: {ok['ask']}"]
                    self.log("cmd_needs_ok", cmd_id=cid, i=i, line=line, ok_id=req["ok_id"], ask=ok["ask"], again=str(e),
                             **spot)
                    break
                except NeedsOK as e:
                    status, ask, ok_id, now = "needs_ok", str(e), secrets.token_hex(4), time.time()
                    self._oks = {k: v for k, v in self._oks.items() if v["at"] > now - OK_KEEP_S}
                    self._oks[ok_id] = new = {"lines": lines, "i": i, "ask": ask, "allow": getattr(e, "allow", ask),
                                              "at": now, "until": now + OK_TTL_S, "spent": False,
                                              "xy": (cmd.x, cmd.y) if cmd.x is not None else None,
                                              "target": getattr(e, "target", None)}
                    if new["xy"]:
                        self._keep_spot(new)
                        await self._mark_held(new["xy"])
                    reply = {"ok_id": ok_id, "ask": ask}
                    if approved:
                        results.append("nothing ran: " + getattr(
                            e, "why", "what is there changed since the user was asked (another row or button); ask about this one"))
                    results.append(f"needs the user's OK: {ask}")
                    self.log("cmd_needs_ok", cmd_id=cid, i=i, line=line, ok_id=ok_id, ask=ask)
                    break
                except Exception as e:
                    status = "error"
                    results.append(f"failed: {e}")
                    self.log("action_error", cmd_id=cid, i=i, line=line, error=str(e), **spot)
                    break
            end = time.time()
            # Where the last click landed, 0-1000 as the models speak: a click by name lands where only the backend knows.
            if at := self.backend.clicked_at:
                w, h = self.frame_size
                reply["at"] = [round(at[0] / w * 1000), round(at[1] / h * 1000)]
        self.show("status", "listening")
        timing = {
            "capture_to_ready_ms": round(1000 * (req.get("ready_ts", recv) - frame_ts)),
            "ready_to_start_ms": round(1000 * (start - req.get("ready_ts", recv))),
            "execution_ms": round(1000 * (end - start)),
        }
        # Frames from here on show the page a command loaded; without it the agent guesses a settle time.
        shown = getattr(self.backend, "shown_at", 0.0)
        shown_ts = shown if shown >= start else None
        self.log("cmd_done", cmd_id=cid, status=status, timing=timing, shown_ts=shown_ts, at=reply.get("at"))
        if status not in ("nack", "needs_ok"):  # a refused or stopped command is not an action to time
            await self.room.local_participant.publish_data(json.dumps({
                "type": "timing", "cmd_id": cid, "source": req.get("source"), "lines": req["lines"], **timing,
                "screen_to_action_ms": round(1000 * (start - frame_ts))}), reliable=True, topic=TOPIC_EVENTS)
        return json.dumps({"cmd_id": cid, "status": status, **reply, "results": results, "timing": timing,
                           "shown_ts": shown_ts})

    async def _rpc_stop(self, data: rtc.RpcInvocationData) -> str:
        self.stop_ts, self.hold_until = time.time(), 0.0
        if self.running:
            self.running.cancel()
        self.log("stop_rpc", reason=data.payload)
        self.show("status", "stopped")
        return "stopped"

    async def _rpc_hold(self, data: rtc.RpcInvocationData) -> str:
        # Deepgram has "Stop." 0.2-0.4 s after its last word: the agent holds the computer from the
        # first word the user says over running work until their words are in.
        on = data.payload == "on"
        self.hold_until = time.time() + HOLD_S if on else 0.0
        if on and self.running:
            self.running.cancel()
        self.log("stop_rpc" if on else "hold_off", reason="hold")
        self.show("status", "held" if on else "listening")
        return "held" if on else "released"

    def held(self, node, xy: tuple[float, float]) -> None:
        """Raises NeedsOK when a click lands on what a step held for the user's yes would click: that step, however
        it is sent again, by id, point or label, from either model (verify7: the executor's click on a cart icon was
        held, and Gemini's bare point at it 0.9 s later bought the track before Sky had asked). node is the element
        the click lands on, or None where the backend cannot tell; xy its point in frame pixels."""
        now = time.time()
        for ok in self._oks.values():
            if ok["spent"] or now >= ok["until"] or not ok["target"]:
                continue
            node0, xy0 = ok["target"]
            if node == node0 if node is not None else max(abs(a - b) for a, b in zip(xy, xy0)) <= HELD_PX:
                e = NeedsOK(ok["ask"])
                e.allow, e.target = ok["allow"], ok["target"]
                raise e

    async def elements(self) -> list[dict]:
        """The backend's list, cut to MAX_LISTED, each with an id: the same element (node) listed before with the
        same role and name, its middle within SAME_PLACE_PX, keeps its id, so an id from an older list still names it."""
        out, used, at = [], set(), time.time()
        items = await self.backend.elements()
        # What is in a dialog first: the user works there, and the long page behind it must not push it past the cut.
        items.sort(key=lambda e: not e.get("group"))
        for e in items[:MAX_LISTED]:
            e["at"] = at
            here, same = middle(e["box"]), self._ids.setdefault((e["role"], e["name"], e.get("node")), [])
            e["id"] = next((i for i in same if i not in used and max(
                abs(a - b) for a, b in zip(middle(self._listed[i]["box"]), here)) <= SAME_PLACE_PX), None) or len(self._listed) + 1
            if e["id"] not in same:
                same.append(e["id"])
            used.add(e["id"])
            self._listed[e["id"]] = e
            out.append(e)
        names = [(e["role"], e["name"]) for e in out]
        for e in out:  # alone of its role and name on the screen: that, at its place, is enough to know it again
            e["unique"] = bool(e["name"]) and names.count((e["role"], e["name"])) == 1
        return out

    async def _rpc_elements(self, data: rtc.RpcInvocationData) -> str:
        """One line per element, as the models read it: #12 button "Next week" 612,88 (its middle, 0-1000), with
        "on" before the place when it is pressed, checked or selected and "focused" when it has the cursor, a field's text
        after it (holds "..."); the
        elements in a dialog come last, after a line naming it: in dialog "New Message":"""
        fw, fh = self.frame_size
        lines = []
        # The page's own title says where it is ("Week of December 13, 2026"), which no button does.
        with contextlib.suppress(Exception):
            st = await asyncio.wait_for(self.backend.state(), 0.3)
            if st.get("title"):
                lines.append('page "{}"{}'.format(st["title"].replace('"', "'"), f' {st["url"]}' if st.get("url") else ""))
        items = await self.elements()
        for group in dict.fromkeys([None, *(e.get("group") for e in items)]):
            if group:
                lines.append('in dialog "{}":'.format(group.replace('"', "'")))
            for e in (e for e in items if e.get("group") == group):
                x, y = middle(e["box"])
                name = ' "{}"'.format(e["name"].replace('"', "'")) if e["name"] else ""
                marks = (" on" if e.get("on") else "") + (" focused" if e.get("focused") else "")
                # What a field holds: Roy's "put it at the top" (12-21) meant nothing to a model that could not see the
                # body was under his signature, nor a subject left in To.
                held = " / ".join(e.get("value", "").split("\n")).strip().replace('"', "'")
                held = f' holds "{held[:60]}{"…" if len(held) > 60 else ""}"' if held else ""
                lines.append(f'#{e["id"]} {e["role"]}{name}{marks} {x / fw * 1000:.0f},{y / fh * 1000:.0f}{held}')
        return "\n".join(lines)

    def _on_transcript(self, reader: rtc.TextStreamReader, identity: str) -> None:
        # Both come from the agent: Sky's lines as itself, the user's words (interim and final) as "user" (sky/text_brain.py).
        if kind := "sky" if identity.startswith("agent-") else "you" if identity == "user" else None:
            asyncio.create_task(self._caption(kind, reader))

    async def _caption(self, kind: str, reader: rtc.TextStreamReader) -> None:
        if not (text := (await reader.read_all()).strip()):
            return
        final = reader.info.attributes.get("lk.transcription_final") == "true"
        if kind != "sky":
            return self.show(kind, text, final=final)
        was = self.board.line
        line = self.board.say(text, json.loads(reader.info.attributes.get("sky.style") or "{}"))
        if self.backend.kind == "browser" and (line["style"] or was and was["style"]):
            await self._paint()
        self.show(kind, text, final=final, **({"style": line["style"]} if line["style"] else {}))
        self.log("caption", text=text, **{"size": marks.CAPTION_SIZE, **line["style"]},
                 drawn=self.overlay is not None or self.backend.kind == "browser" and bool(line["style"]))

    async def _rpc_show(self, data: rtc.RpcInvocationData) -> str:
        """Draws on the screen over any app, or clears what was drawn (protocol.py), and logs each item as it shows."""
        if self.backend.kind == "desktop" and self.overlay is None:
            raise rtc.RpcError(rtc.RpcError.ErrorCode.APPLICATION_ERROR, "nothing drawn: the overlay is off (SKY_OVERLAY=0)")
        req = json.loads(data.payload or "{}")
        drawn, gone, errors = self.board.show(req.get("items") or [], req.get("clear") or [])
        if self.backend.kind == "browser":
            await self._paint()
        else:
            if "caption" in gone:
                self.show("clear")
            self.show("marks", items=list(self.board.items.values()))
        for i in gone:
            self.log("mark_cleared", id=i)
        for m in drawn:
            self.log("mark_shown", **m)
        for e in errors:
            self.log("mark_refused", error=e)
        return json.dumps({"shown": [marks.describe(m) for m in drawn], "cleared": gone, "errors": errors})

    async def _mark_held(self, xy) -> None:
        """An amber box where a held click would land, so the user sees what waits for their yes; the next command clears it."""
        w, h = self.frame_size
        x, y = 1000 * xy[0] / w, 1000 * xy[1] / h
        await self._board([{"type": "rect", "id": "held", "box": [x - 30, y - 22, x + 30, y + 22], "color": "#f5a623", "width": 4},
                           {"type": "text", "id": "held_label", "text": "Say yes to do this", "x": max(0, x - 30), "y": max(12, y - 40),
                            "color": "#f5a623", "size": 18}], [])

    async def _clear_held(self) -> None:
        if "held" in self.board.items:
            await self._board([], ["held", "held_label"])

    async def _board(self, items: list, clear: list) -> None:
        if self.backend.kind == "desktop" and self.overlay is None:
            return
        drawn, gone, _ = self.board.show(items, clear)
        if self.backend.kind == "browser":
            await self._paint()
        else:
            self.show("marks", items=list(self.board.items.values()))
        for m in drawn:
            self.log("mark_shown", **m)
        for i in gone:
            self.log("mark_cleared", id=i)

    async def _paint(self) -> None:
        """The board in the agent's page: Sky's drawings, and its line once the user had it restyled (the voice page
        shows the others)."""
        line = self.board.line if self.board.line and self.board.line["style"] else None
        try:
            await self.backend.show(list(self.board.items.values()), line)
        except Exception as e:  # a page coming in: it gets the board once loaded
            self.log("paint_failed", error=repr(e))

    def show(self, kind: str, text: str = "", **more) -> None:
        """One message for the overlay over the desktop (sky/overlay.py). Once its process is gone, the computer goes on without it."""
        if self.overlay is None:
            return
        try:
            self.overlay.stdin.write(json.dumps({"kind": kind, "text": text, **more}).encode() + b"\n")
        except OSError:
            self.log("overlay_gone", code=self.overlay.poll())
            self.overlay = None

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

    async def read_icon(self, x: float, y: float, screen=None) -> str | None:
        """What the executor's vision model (sky/fast.py) reads the icon at frame point (x, y) of screen (the newest
        frame by default) as, or None without one: an icon-only trash can or cart then asks first, as a named one
        does (12-20 baseline: deleted with no question in 2 of 3 runs)."""
        if not (url := server_url()) or self._latest is None:
            return None
        crop = (screen or self._latest.image).crop((x - ICON_PX, y - ICON_PX, x + ICON_PX, y + ICON_PX)).resize((4 * ICON_PX, 4 * ICON_PX))
        jpeg = io.BytesIO()
        crop.save(jpeg, "JPEG", quality=90)
        self._http = self._http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3))
        t0 = time.time()
        try:
            reading = await read(self._http, url, jpeg.getvalue())
        except Exception as e:  # the GPU is down or slow: the model's own words decide alone
            self.log("read_icon_failed", error=repr(e))
            return None
        self.log("read_icon", at=[round(x), round(y)], reading=reading, ms=round(1000 * (time.time() - t0)))
        return reading

    async def close(self) -> None:
        if self.overlay:
            self.overlay.terminate()
        if self._http:
            await self._http.close()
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
