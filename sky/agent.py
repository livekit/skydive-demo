"""The LiveKit agent: Gemini Live hears the user and watches the computer's screen track,
and acts through one tool. Simple phrases bypass the model via a streaming transcript.

    python -m sky.agent dev       (LIVEKIT_URL/KEY/SECRET, GOOGLE_API_KEY, DEEPGRAM_API_KEY)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid

from google.genai import types
from livekit import rtc
from livekit.agents import Agent, AgentSession, JobContext, WorkerOptions, cli, function_tool, stt
from livekit.agents.utils import images
from livekit.agents.voice import io as vio
from livekit.agents.voice import room_io
from livekit.plugins import deepgram, google

from . import grammar
from .log import EventLog
from .protocol import RPC_ACT, RPC_STOP, TOPIC_EVENTS, parse_line

COMPUTER = "computer"
BASE_FPS = float(os.environ.get("SKY_BASE_FPS", "1"))
BURST_FPS = float(os.environ.get("SKY_BURST_FPS", "3"))
BURST_S = 2.0

INSTRUCTIONS = """You are Sky, a voice assistant that operates the user's computer. You hear the user live and see their screen as a video (the newest frame is the current screen; a browser window with its address bar at the top).

Act with the `act` tool as soon as the request is clear, even before the user finishes speaking. Harmless steps need no permission. Put several steps in one call when you can (for example: click the search field, type, press enter). After acting, look at the next frames to check the result and continue until the task is done.

Command lines for `act`, one action per line:
  click "visible label"      prefer this: the text, placeholder or name of a button, link or field
  click X Y                  only if there is no label; X and Y are 0-1000 across and down the frame
  type "text"                types into the focused field
  press enter | press tab | press cmd+a | press escape
  scroll down 2 | scroll up 1
  open example.com           go straight to a website
  back | forward | wait 500

Rules:
- The user's simple commands "scroll down", "scroll up", "go back", "go forward" and "stop" are executed automatically. Never call act for them; just continue.
- If the user corrects you mid-task, drop the old plan immediately and follow the new instruction.
- Before submitting a form, sending a message, buying or deleting anything, stop and ask the user to confirm.
- If a result says the user took over or said stop, do nothing until the user asks again.
- Speak briefly: a few words to confirm what you are doing. Never read out coordinates or URLs."""


class ScreenPump(vio.VideoInput):
    """Forwards the newest computer frame to the model: a base rate when idle, a burst right
    after an action, since the next step usually depends on what that action changed."""

    def __init__(self, log: EventLog) -> None:
        super().__init__(label="computer-screen")
        self.log = log
        self.latest: rtc.VideoFrame | None = None
        self.latest_ts = 0.0
        self.pushed_ts = 0.0  # receive time of the newest frame the model has been sent
        self.last_push = 0.0
        self.last_act = 0.0
        self.new_frame = asyncio.Event()

    def offer(self, frame: rtc.VideoFrame) -> None:
        self.latest, self.latest_ts = frame, time.time()
        self.new_frame.set()

    async def __anext__(self) -> rtc.VideoFrame:
        while True:
            await self.new_frame.wait()
            fps = BURST_FPS if time.time() - self.last_act < BURST_S else BASE_FPS
            wait = self.last_push + 1 / fps - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            self.new_frame.clear()
            self.last_push = time.time()
            self.pushed_ts = self.latest_ts
            self.log("frame_pushed", frame_ts=self.latest_ts, fps=fps)
            return self.latest


class Controller:
    def __init__(self, ctx: JobContext, log: EventLog, pump: ScreenPump) -> None:
        self.ctx, self.log, self.pump = ctx, log, pump
        self.session: AgentSession | None = None
        self.paused = False
        self.instant: tuple[set[str], float] = (set(), 0.0)

    async def send(self, lines: list[str], source: str) -> dict:
        ready = time.time()
        cid = uuid.uuid4().hex[:8]
        self.pump.last_act = ready
        self.log("cmd_sent", cmd_id=cid, lines=lines, source=source, frame_ts=self.pump.pushed_ts)
        payload = {"cmd_id": cid, "lines": lines, "frame_ts": self.pump.pushed_ts or ready,
                   "ready_ts": ready, "source": source}
        resp = await self.ctx.room.local_participant.perform_rpc(
            destination_identity=COMPUTER, method=RPC_ACT, payload=json.dumps(payload), response_timeout=60
        )
        out = json.loads(resp)
        self.log("cmd_result", cmd_id=cid, status=out["status"], results=out["results"], timing=out["timing"])
        return out

    async def act(self, lines: list[str]) -> str:
        if self.paused:
            return "The user said stop. Do nothing until they ask for something new."
        keys = {_key(line) for line in lines}
        done, at = self.instant
        if keys <= done and time.time() - at < 3:
            return "Already done automatically."
        for line in lines:
            try:
                parse_line(line)
            except ValueError as e:
                return f"Not run, bad command line: {e}"
        out = await self.send(lines, "model")
        return f"{out['status']}: " + "; ".join(out["results"])

    async def stop(self, why: str) -> None:
        self.paused = True
        self.log("stop", why=why)
        if self.session:
            self.session.interrupt()
        await self.ctx.room.local_participant.perform_rpc(
            destination_identity=COMPUTER, method=RPC_STOP, payload=why, response_timeout=5
        )

    async def on_transcript(self, text: str, final: bool) -> None:
        action = grammar.match(text)
        if action == grammar.STOP:
            if not self.paused:
                self.log("instant", text=text, action="stop", final=final)
                await self.stop("spoken stop")
            return
        if final and grammar.normalize(text):
            self.paused = False
        if action and time.time() - self.instant[1] > 1.5:
            self.instant = ({_key(line) for line in action}, time.time())
            self.log("instant", text=text, action=action, final=final)
            await self.send(action, "instant")


def _key(line: str) -> str:
    c = parse_line(line)
    return f"{c.verb} {c.text or ''}".strip()


class Sky(Agent):
    def __init__(self, ctrl: Controller) -> None:
        super().__init__(instructions=INSTRUCTIONS)
        self.ctrl = ctrl

    @function_tool
    async def act(self, lines: list[str]) -> str:
        """Run command lines on the user's computer, in order, and return what happened.

        Args:
            lines: one command per item, e.g. ['click "Search"', 'type "WebRTC"', 'press enter']
        """
        return await self.ctrl.act(lines)


async def _instant_stt(ctrl: Controller, track: rtc.Track) -> None:
    dg = deepgram.STT(model="nova-3", language="en-US", interim_results=True, endpointing_ms=50)
    stream = dg.stream()
    audio = rtc.AudioStream.from_track(track=track, sample_rate=16000, num_channels=1)

    async def pump_audio() -> None:
        async for ev in audio:
            stream.push_frame(ev.frame)

    task = asyncio.create_task(pump_audio())
    try:
        async for ev in stream:
            if ev.type in (stt.SpeechEventType.INTERIM_TRANSCRIPT, stt.SpeechEventType.FINAL_TRANSCRIPT):
                text = ev.alternatives[0].text if ev.alternatives else ""
                final = ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT
                if text:
                    ctrl.log("stt", text=text, final=final)
                    await ctrl.on_transcript(text, final)
            elif ev.type == stt.SpeechEventType.END_OF_SPEECH:
                ctrl.log("stt_end_of_speech")
    finally:
        task.cancel()


async def entrypoint(ctx: JobContext) -> None:
    # Test rooms ("t-...") get their scripted voice from the computer client itself.
    voice_from = COMPUTER if ctx.room.name.startswith("t-") else "user"
    log = EventLog(os.path.join(os.environ.get("SKY_LOG_DIR", "out/agent"), f"{ctx.room.name}.jsonl"))
    await ctx.connect()
    pump = ScreenPump(log)
    ctrl = Controller(ctx, log, pump)

    def on_track(track: rtc.Track, pub: rtc.RemoteTrackPublication, p: rtc.RemoteParticipant) -> None:
        if p.identity == COMPUTER and pub.source == rtc.TrackSource.SOURCE_SCREENSHARE:
            asyncio.create_task(_read_screen(track, pump))
        if p.identity == voice_from and pub.source == rtc.TrackSource.SOURCE_MICROPHONE:
            asyncio.create_task(_instant_stt(ctrl, track))

    ctx.room.on("track_subscribed", on_track)

    def on_data(pkt: rtc.DataPacket) -> None:
        if pkt.topic != TOPIC_EVENTS:
            return
        ev = json.loads(pkt.data)
        log("computer_event", **ev)
        if ev["type"] == "stop":
            asyncio.create_task(ctrl.stop("esc twice"))

    ctx.room.on("data_received", on_data)

    llm = google.realtime.RealtimeModel(
        model=os.environ.get("SKY_MODEL", "gemini-4-live"),
        voice="Puck",
        temperature=0.4,
        image_encode_options=images.EncodeOptions(format="JPEG", quality=80),
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        context_window_compression=types.ContextWindowCompressionConfig(
            trigger_tokens=100_000, sliding_window=types.SlidingWindow(target_tokens=60_000)
        ),
    )
    session = AgentSession(llm=llm, video_sampler=None)
    ctrl.session = session

    @session.on("function_tools_executed")
    def _tools(ev) -> None:
        log("tools_executed", calls=[c.name for c in ev.function_calls])

    @session.on("conversation_item_added")
    def _item(ev) -> None:
        item = ev.item
        if getattr(item, "role", None) in ("user", "assistant"):
            log("say_" + item.role, text=getattr(item, "text_content", ""))

    await session.start(
        agent=Sky(ctrl),
        room=ctx.room,
        room_options=room_io.RoomOptions(participant_identity=voice_from, video_input=False),
    )
    session.input.video = pump
    log("agent_ready", room=ctx.room.name, voice_from=voice_from)


async def _read_screen(track: rtc.Track, pump: ScreenPump) -> None:
    async for ev in rtc.VideoStream(track):
        pump.offer(ev.frame)


if __name__ == "__main__":
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint))
