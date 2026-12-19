"""The LiveKit agent: Gemini Live hears the user and watches the computer's screen track,
and acts through one tool. Simple phrases bypass the model via a streaming transcript.

    python -m sky.agent dev       (LIVEKIT_URL/KEY/SECRET, GOOGLE_API_KEY, DEEPGRAM_API_KEY)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from collections import deque

import numpy as np

from google.genai import types
from livekit import rtc
from livekit.agents import Agent, AgentSession, JobContext, WorkerOptions, cli, function_tool, stt
from livekit.agents import vad as vad_events
from livekit.agents.utils import images
from livekit.agents.voice import io as vio
from livekit.agents.voice import room_io
from livekit.plugins import deepgram, google, silero

from . import delegate, grammar
from .fast import FastExecutor
from .log import EventLog
from .protocol import RPC_ACT, RPC_STOP, TOPIC_EVENTS, parse_line

COMPUTER = "computer"
BASE_FPS = float(os.environ.get("SKY_BASE_FPS", "1"))
BURST_FPS = float(os.environ.get("SKY_BURST_FPS", "3"))
BURST_S = 2.0
REACTION_S = float(os.environ.get("SKY_REACTION_S", "0.5"))
VAD_SILENCE_S = float(os.environ.get("SKY_VAD_SILENCE_S", "0.1"))
# A one-off executor goal holds its next command while the user talks, until Gemini has had this
# long after their final words to replace it: at 2.5 s the old plan ran on once (T4), Gemini's new
# goal came 5.7 s after the correction (speech end → its first command is 1.2 s at p50).
RESUME_S = 6.0
# "Yes, ... but use my work email": Deepgram ends "Yes." at the pause, so the answer is all the user
# says until they have been quiet this long.
ANSWER_GAP_S = 0.6
CODE = os.path.getmtime(__file__)  # logged so a run shows which version of this file it ran

INSTRUCTIONS = """You are Sky, a voice assistant that operates the user's computer. You hear the user live and see their screen as a video (the newest frame is the current screen; a browser window with its address bar at the top).

Act with the `act` tool as soon as the request is clear, even before the user finishes speaking. Harmless steps need no permission. Put several steps in one call when you can (for example: click the search field, type, press enter). After acting, look at the next frames to check the result and continue until the task is done.

When the user names a website, go there with `open` (for example: open wikipedia.org) and use that site's own search box. Never type into a search engine unless the user asks for a web search.

Never say you are doing something without calling `act` or `do` for it in the same turn.

When the user asks you to write or build something, such as a script, a small program or a document, do not do it on the screen: hand it to Claude Code with the `delegate` tool, passing the request in the user's own words with every detail they gave. It works in the background: say in a few words that Claude Code is on it, then keep helping the user with anything else. You will be told when it is done; then tell the user in a sentence or two what it made.

Command lines for `act`, one action per line:
  click "visible label"      prefer this: the text, placeholder or name of a button, link or field
  click X Y                  only if there is no label; X and Y are 0-1000 across and down the frame
  type "text"                types into the focused field
  press enter | press tab | press cmd+a | press escape
  scroll down 2 | scroll up 1
  open example.com           go straight to a website
  back | forward | wait 500
To pick from a dropdown, click the option's text directly, e.g. click "Training". Never press enter in a dropdown.

Rules:
- The user's simple commands "scroll down", "scroll up", "go back", "go forward" and "stop" are executed automatically. Never call act or do for them; just continue.
- If the user corrects you mid-task, drop the old plan immediately and follow the new instruction.
- The computer holds back any step that would submit a form, send a message, buy, pay or delete until the user says yes out loud. So never ask for permission yourself: when the user asked for such a step, call act or do for it. When a result asks for the user's OK, ask them the question it gives, word for word, and wait. If they say yes, the step runs by itself and you will be told; never call act or do for it again.
- If a result says the user took over or said stop, do nothing until the user asks again.
- Speak briefly: a few words to confirm what you are doing. Never read out coordinates or URLs."""

# Only when the executor's model server answers at the start of the session.
DO_INSTRUCTIONS = """

For work on the screen, prefer `do`: it hands the steps to a fast executor that looks at every new frame and clicks and types at once. Give it concrete steps with the exact labels and text, for example do('Open wikipedia.org, click the "Search Wikipedia" box, type "WebRTC" and press enter') or do('Type "Ada Lovelace" into "Full name", type "ada@example.com" into "Email", pick "Training" in "Track". Do not submit.'). For something that repeats until the user says stop, such as clicking a button every time it appears, set until_stopped=true and pass the user's own words for what to click, with every kind of thing they named (for example "the blue button", or "every Accept button or Retry link"), not the text it shows right now, which may change. Use `act` only for a single command you can give right away, or when `do` reports a problem it cannot get past; `act` runs its lines once, so never use it for something that repeats. For a correction, call `do` again with the new steps: it replaces the running ones. While the user talks, the executor waits; if they did not change the request, it goes on by itself a few seconds later."""
DO_STARTED = ("The executor is on it in the background; you will be told when it is done or stops. "
              "If you have not told the user yet, tell them in a few words.")
TAKEN_OVER = ("The user took over the mouse and keyboard, so everything on the screen was stopped. Do not call act "
              "or do until the user asks you for something again.")


class ScreenPump(vio.VideoInput):
    """Forwards the newest computer frame to the model: a base rate when idle, a burst right
    after an action, since the next step usually depends on what that action changed."""

    def __init__(self, log: EventLog) -> None:
        super().__init__(label="computer-screen")
        self.log = log
        self.latest: rtc.VideoFrame | None = None
        self.latest_capture = 0.0
        self.pushed: deque[tuple[float, float]] = deque(maxlen=64)  # (push time, capture time)
        self.last_push = 0.0
        self.last_act = 0.0
        self.new_frame = asyncio.Event()

    def offer(self, frame: rtc.VideoFrame, capture_ts: float) -> None:
        self.latest, self.latest_capture = frame, capture_ts
        self.new_frame.set()

    def decision_ts(self, now: float) -> float:
        """Capture time of the newest frame the model had for at least REACTION_S: a tool call
        can't reflect a frame it received a moment ago."""
        seen = [cap for push, cap in self.pushed if push <= now - REACTION_S]
        return seen[-1] if seen else 0.0

    async def __anext__(self) -> rtc.VideoFrame:
        while True:
            await self.new_frame.wait()
            fps = BURST_FPS if time.time() - self.last_act < BURST_S else BASE_FPS
            wait = self.last_push + 1 / fps - time.time()
            if wait > 0:
                # Short sleeps so an action that starts a burst is noticed right away.
                await asyncio.sleep(min(wait, 1 / BURST_FPS))
                continue
            self.new_frame.clear()
            self.last_push = time.time()
            self.pushed.append((self.last_push, self.latest_capture))
            self.log("frame_pushed", frame_ts=self.latest_capture, fps=fps)
            return self.latest


# Gemini sometimes answers a request with "Opening Wikipedia for you." and no act call, or a
# step's result with "Submitting your registration now." (t2y, 2 of 3 runs) or "Going to
# Wikipedia to search." (live_path) and no act. It also narrates steps it already took in the
# same words ("Let me switch that search"): only an announcement that started after its last
# act counts, once per request, and the nudge lets it answer that the request is done.
ANNOUNCES = re.compile(r"\b(i'll|i will|let me|i'm going to)\b|^(going|heading|opening|selecting|searching|clicking|typing|filling|entering|navigating|submitting|switching)\b", re.I)
YES = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|go ahead|do it|confirm(ed)?|please do)\b", re.I)
NO = re.compile(r"\b(no|nope|not|don'?t|never|wait|stop|cancel|but)\b", re.I)
NUDGE = ("If the user's request is not finished, call act or do for the next step now. If it is finished, "
         "say so in a few words.")


class Controller:
    def __init__(self, ctx: JobContext, log: EventLog, pump: ScreenPump) -> None:
        self.ctx, self.log, self.pump = ctx, log, pump
        self.session: AgentSession | None = None
        self.paused = False
        self.instant: tuple[set[str], float] = (set(), 0.0)
        self.instant_confirmed = False  # the final transcript was exactly the instant phrase
        self.stopped_at = 0.0
        self.speech_onset = 0.0  # when the agent last heard the user start speaking
        self.talking = False  # the user's mic is loud right now
        self.input_at = 0.0  # the user's last mouse/keyboard input on the computer
        self.last_act_at = 0.0
        self.state, self.state_at, self.speaking_at = "", 0.0, 0.0
        self.acting, self.result = False, (0.0, "")  # (time, status) of the last model act
        self.said = (0.0, "")  # (start, text) of the model's last utterance
        self.nudged_at = 0.0
        self.fast: FastExecutor | None = None
        self.doing: asyncio.Task | None = None  # the executor's run for the latest do
        self.held_at = 0.0  # when the user took over the mouse/keyboard; 0 once they spoke again
        # A step the computer held back for the user's OK: {ok_id, lines, ask, source, frame_ts, at, asked}
        self.pending: dict | None = None
        self.ok_done = (0.0, [], "")  # (time, lines, result) of the last step run on the user's yes

    async def send(self, lines: list[str], source: str, frame_ts: float | None = None, ok_id: str | None = None) -> dict:
        if self.held_at and source != "instant":  # a decision made before the takeover reached us
            self.log("cmd_held", lines=lines, source=source)
            return {"status": "nack", "results": ["not run: " + TAKEN_OVER], "timing": {}}
        ready = time.time()
        cid = uuid.uuid4().hex[:8]
        self.pump.last_act = ready
        # A spoken instant command is the user's fresh intent, not a reading of the screen. The
        # fast executor knows exactly which frame it decided on.
        if frame_ts is None:
            frame_ts = ready if source == "instant" else self.pump.decision_ts(ready)
        self.log("cmd_sent", cmd_id=cid, lines=lines, source=source, frame_ts=frame_ts, ok_id=ok_id)
        payload = {"cmd_id": cid, "lines": lines, "frame_ts": frame_ts, "ready_ts": ready, "source": source}
        if ok_id:
            payload["ok_id"] = ok_id
        resp = await self.ctx.room.local_participant.perform_rpc(
            destination_identity=COMPUTER, method=RPC_ACT, payload=json.dumps(payload), response_timeout=60
        )
        out = json.loads(resp)
        self.log("cmd_result", cmd_id=cid, status=out["status"], results=out["results"], timing=out["timing"])
        if out["status"] == "needs_ok":
            self.pending = {"ok_id": out["ok_id"], "lines": lines, "ask": out.get("ask") or out["results"][-1],
                            "source": source, "frame_ts": frame_ts, "at": time.time(), "asked": 0.0,
                            "heard": "", "heard_at": 0.0}
            self.log("ok_pending", ok_id=self.pending["ok_id"], ask=self.pending["ask"])
        return out

    def ask_user(self) -> str:
        return (f"Not run yet: it needs the user's OK. Ask them exactly: \"Should I {self.pending['ask']}?\" and wait. "
                "If they say yes, it runs by itself and you will be told; do not call act or do for it.")

    def take_over(self) -> None:
        """The user moved the mouse or typed: everything the agent started on the screen stops, and
        no model or executor command runs until the user speaks again."""
        self.input_at = time.time()
        if self.held_at:
            return
        self.held_at = self.input_at
        was_doing = bool(self.fast and self.fast.busy)
        self.log("held", was_doing=was_doing, acting=self.acting)
        self.doing = None  # its result must not tell Gemini to go on
        if self.fast:
            self.fast.stop()
        # A model act in flight returns TAKEN_OVER itself; Gemini thinking between steps hears it on its next call.
        if was_doing and self.session:
            self.session.generate_reply(instructions=TAKEN_OVER + " Tell the user in a few words that you will wait.")

    async def act(self, lines: list[str]) -> str:
        self.last_act_at = time.time()
        if self.paused:
            return "The user said stop. Do nothing until they ask for something new."
        if self.held_at:
            return TAKEN_OVER
        try:
            keys = {_key(line) for line in lines}
        except ValueError as e:
            return f"Not run, bad command line: {e}"
        done, at = self.instant
        if self.instant_confirmed and keys <= done and time.time() - at < 3:
            return "Already done automatically."
        # Hearing the yes itself, Gemini resends the step, often just its last line.
        if (p := self.pending) and (p["heard"] or set(lines) <= set(p["lines"])):
            return ("It runs by itself if the user's answer is yes; do not call act for it." if p["heard"]
                    else self.ask_user())
        if set(lines) <= set(self.ok_done[1]) and time.time() - self.ok_done[0] < 10:
            return f"Already done on the user's yes: {self.ok_done[2]}"
        if self.fast and self.fast.busy:  # the model's newest step replaces the executor's goal
            self.log("do_replaced_by_act")
            self.fast.stop()
        self.acting = True
        try:
            out = await self.send(lines, "model")
        finally:
            self.acting = False
        self.result = (time.time(), out["status"])
        result = f"{out['status']}: " + "; ".join(out["results"])
        if self.held_at:
            return result + ". Then " + TAKEN_OVER
        if out["status"] == "needs_ok":
            return self.ask_user()
        # The model sometimes took a step's result as the end of the request (opened the site,
        # never searched).
        return result + (". Check the new screen and do the next step until the request is done."
                         if out["status"] == "ok" else "")

    async def do(self, goal: str, until_stopped: bool) -> str:
        self.last_act_at = time.time()
        if self.paused:
            return "The user said stop. Do nothing until they ask for something new."
        if self.held_at:
            return TAKEN_OVER
        self.log("do", goal=goal, until_stopped=until_stopped)
        # In the background, not blocking the tool call: blocked, Gemini stayed silent until the
        # executor was done (first words 6.3 s after the user, p50 of 6 runs, and none during T7)
        # instead of 2.2 s, and the tasks took as long either way (out/blk-b vs out/blk-nb).
        self.doing = asyncio.create_task(self._do_and_report(goal, until_stopped))
        return DO_STARTED

    async def _do_and_report(self, goal: str, until_stopped: bool) -> None:
        result = await self.fast.run(goal, max_steps=300 if until_stopped else None, repeat=until_stopped)
        self.result = (time.time(), "ok" if result.startswith("done") else "stopped")
        self.log("do_result", goal=goal, result=result)
        if self.doing is not asyncio.current_task() or self.paused or self.held_at:
            return  # replaced by a newer goal, or the user said stop or took over: nobody waits for this result
        if result.startswith("needs") and self.pending:
            news = f"The executor did part of \"{goal}\" ({result.split('; done so far: ')[-1]}). " + self.ask_user()
        else:
            news = (f"The executor's result for \"{goal}\": {result}"
                    + ("; do it with act instead" if result.startswith("failed") else "")
                    + ". Go on with the user's request, or tell them in a few words that it is done.")
        self.session.generate_reply(instructions=news)

    async def _answer(self, p: dict) -> None:
        """Once the user stops talking: their whole answer runs the held-back step or drops it."""
        while self.pending is p and (self.talking or time.time() - p["heard_at"] < ANSWER_GAP_S):
            await asyncio.sleep(0.1)
        if self.pending is not p:
            return  # a stop, or a new refusal
        self.pending = None
        if not (YES.search(p["heard"]) and not NO.search(p["heard"])):
            self.log("ok_dropped", ok_id=p["ok_id"], heard=p["heard"])
            return
        self.log("ok_yes", ok_id=p["ok_id"], lines=p["lines"], heard=p["heard"])
        out = await self.send(p["lines"], p["source"], frame_ts=p["frame_ts"], ok_id=p["ok_id"])
        result = f"{out['status']}: " + "; ".join(out["results"])
        if out["status"] == "needs_ok":
            news = "The step was refused again. " + self.ask_user()
        else:
            self.ok_done = (time.time(), p["lines"], result)
            news = (f"The user said yes, so this ran: {p['ask']} → {result}. Tell them in a few words, then go on "
                    "with their request if anything is left.")
        self.session.generate_reply(instructions=news)

    def on_state(self, state: str) -> None:
        self.state, self.state_at = state, time.time()
        if state == "speaking":
            self.speaking_at = self.state_at
            if self.pending and not self.pending["asked"]:
                self.pending["asked"] = self.state_at  # the first thing Gemini says after the refusal: its question
        elif state == "listening":
            asyncio.create_task(self._nudge_if_announced(self.state_at))
        elif state == "thinking":
            asyncio.create_task(self._nudge_if_silent(self.state_at))

    def _may_nudge(self, since: float) -> bool:
        return (not self.paused and not self.acting and not (self.fast and self.fast.busy) and not self.pending
                and self.speech_onset < since  # the user hasn't spoken since
                and self.input_at < self.speech_onset  # nor taken over during this request
                and self.nudged_at < self.speech_onset  # once per request
                and time.time() - self.instant[1] > 5)  # it was narrating an instant command

    def _nudge(self, why: str, instructions: str = NUDGE) -> None:
        self.nudged_at = time.time()
        self.log("nudge", why=why, said=self.said[1])
        self.session.generate_reply(instructions=instructions)

    async def _nudge_if_announced(self, at: float) -> None:
        await asyncio.sleep(2.5)
        start, text = self.said
        if (self.state_at == at and self._may_nudge(start) and self.last_act_at < start
                and ANNOUNCES.search(text.strip())):
            self._nudge("announced a step and ended its turn")

    async def _nudge_if_silent(self, at: float) -> None:
        # Twice an ok result went back and the model never answered it, stuck in "thinking".
        while self.state_at == at:
            await asyncio.sleep(0.5)
            done_at, status = self.result
            if (status == "ok" and done_at > self.speech_onset  # a step of the current request
                    and time.time() - max(at, done_at) > 5 and self._may_nudge(at)):
                self._nudge("no answer to a step's result")
                return

    def on_user_turn(self) -> None:
        asyncio.create_task(self._nudge_if_unanswered(time.time()))

    async def _nudge_if_unanswered(self, heard: float) -> None:
        # Once, after the user cut into its reply, the model took their next request and stayed
        # silent until something else woke it 6 s later.
        await asyncio.sleep(2.5)
        if (self.state == "listening" and self.state_at < heard
                and max(self.speaking_at, self.last_act_at, self.instant[1]) < self.speech_onset
                and self._may_nudge(heard)):
            self._nudge("no answer to the user's turn", "Answer the user's last request now.")

    def hand_off(self, task: str) -> str:
        jid = delegate.start(task, on_done=self._handed_back)
        self.nudged_at = time.time()  # handing off is acting: "I'll have Claude Code..." needs no nudge
        self.log("delegate_start", job=jid, task=task)
        return ("Claude Code is working on it in the background; you will be told when it is done. "
                "If you have not told the user yet, tell them in a few words.")

    async def _handed_back(self, st: dict) -> None:
        self.log("delegate_done", **{k: st[k] for k in ("id", "state", "seconds", "summary", "files", "dir")})
        # Its summary once put the script "on your desktop"; it is only ever in its own folder.
        where = os.path.relpath(st["dir"], os.path.dirname(os.path.dirname(__file__)))
        news = (f"Claude Code finished the task \"{st['task']}\" and reports: {st['summary']} The files "
                f"({', '.join(st['files']) or 'none'}) are in the folder {where} of the Sky demo, not on the desktop: "
                "say they are in Sky's delegate folder." if st["state"] == "done"
                else f"Claude Code could not finish the task \"{st['task']}\": {st['summary']}")
        self.nudged_at = time.time()  # the report is no request: "let me know if..." must not draw a nudge
        self.session.generate_reply(instructions=news + " Tell the user now, in one or two short sentences of your own.")

    async def stop(self, why: str) -> None:
        self.paused, self.stopped_at = True, time.time()
        self.pending = None
        self.log("stop", why=why)
        if self.fast:
            self.fast.stop()
        try:
            await self.ctx.room.local_participant.perform_rpc(
                destination_identity=COMPUTER, method=RPC_STOP, payload=why, response_timeout=5
            )
        except Exception as e:
            self.log("stop_rpc_failed", error=str(e))
        if self.session:
            try:
                self.session.interrupt()
            except RuntimeError:
                pass  # session not running yet or already closed

    async def on_transcript(self, text: str, final: bool) -> None:
        action = grammar.match(text)
        if action == grammar.STOP:
            if not self.paused:  # stopping on an interim is safe, and every ms counts here
                self.log("instant", text=text, action="stop", final=final)
                await self.stop("spoken stop")
            return
        if self.paused and self.speech_onset <= self.stopped_at:
            return  # a late transcript of words said before the stop must not undo it
        if final and grammar.normalize(text):
            self.paused = False
        if self.held_at and self.speech_onset > self.held_at and grammar.normalize(text):
            self.log("hold_released", text=text)
            self.held_at = 0.0
        if (self.fast and self.fast.busy and not self.fast.repeat and self.speech_onset > self.last_act_at
                and grammar.normalize(text)):
            # "No, wait, search for X instead": the old goal's next steps must not run meanwhile.
            self.fast.pause()
            if final:
                asyncio.create_task(self._resume_after(self.speech_onset))
        if final and self.pending and self.speech_onset > self.pending["at"]:
            p = self.pending
            if self.speech_onset > p["asked"] > 0:
                if not p["heard"]:
                    asyncio.create_task(self._answer(p))
                p["heard"], p["heard_at"] = (p["heard"] + " " + text).strip(), time.time()
            else:
                self.pending = None  # they spoke before being asked: that is no answer
                self.log("ok_dropped", ok_id=p["ok_id"], heard=text)
        # An interim that already ends a sentence ("Scroll down.") comes ~200 ms before the
        # final. If the final turns out longer, the extra scroll is harmless, and the model's
        # own action is not swallowed because instant_confirmed stays False.
        sentence_done = final or text.rstrip().endswith((".", "!", "?", "。"))
        if action and sentence_done and time.time() - self.instant[1] > 1.5:
            self.instant = ({_key(line) for line in action}, time.time())
            self.log("instant", text=text, action=action, final=final)
            asyncio.create_task(self._send_logged(action))
        if final:
            self.instant_confirmed = bool(action) and time.time() - self.instant[1] < 3

    async def _resume_after(self, onset: float) -> None:
        await asyncio.sleep(RESUME_S)
        if self.speech_onset == onset and self.fast:  # the user said no more, and Gemini kept the goal
            self.fast.resume()

    async def _send_logged(self, lines: list[str]) -> None:
        try:
            await self.send(lines, "instant")
        except Exception as e:
            self.log("instant_failed", error=str(e))


def _key(line: str) -> str:
    c = parse_line(line)  # amount ignored: the model echoing "scroll down 2" for the same words is a repeat
    return " ".join(str(v) for v in (c.verb, c.target, c.text) if v is not None).lower()


class Sky(Agent):
    def __init__(self, ctrl: Controller) -> None:
        # Offered without an executor, `do` could be picked over act and only answer "not running".
        @function_tool
        async def do(goal: str, until_stopped: bool = False) -> str:
            """Hand on-screen steps to the fast executor, which looks at every new frame and clicks or
            types one step at a time until they are done. Spell the steps out, e.g. 'Click the
            "Search Wikipedia" box, type "WebRTC" and press enter'.

            Args:
                goal: one or two sentences naming the site, fields, buttons and text to use
                until_stopped: true for something to keep doing until the user says stop, e.g. 'Click the blue button every time it appears'
            """
            return await ctrl.do(goal, until_stopped)

        super().__init__(instructions=INSTRUCTIONS + (DO_INSTRUCTIONS if ctrl.fast else ""),
                         tools=[do] if ctrl.fast else [])
        self.ctrl = ctrl

    @function_tool
    async def act(self, lines: list[str]) -> str:
        """Run command lines on the user's computer, in order, and return what happened.

        Args:
            lines: one command per item, e.g. ['click "Search"', 'type "WebRTC"', 'press enter']
        """
        return await self.ctrl.act(lines)

    @function_tool
    async def delegate(self, task: str) -> str:
        """Hand a writing or coding task (a script, a small program, a document) to Claude Code,
        which works on it in the background and reports back when done.

        Args:
            task: the user's request in their own words, with every detail they gave
        """
        return self.ctrl.hand_off(task)


async def _instant_stt(ctrl: Controller, track: rtc.Track) -> None:
    dg = deepgram.STT(model="nova-3", language="en-US", interim_results=True, endpointing_ms=100)
    stream = dg.stream()
    vad = (await asyncio.to_thread(silero.VAD.load, min_silence_duration=VAD_SILENCE_S)).stream()
    audio = rtc.AudioStream.from_track(track=track, sample_rate=16000, num_channels=1)

    # One Finalize per utterance: two in a row once lost "Scroll" from "Scroll down."
    finalized = False

    async def pump_audio() -> None:
        # Clean audio that stays quiet for 100 ms also ends the utterance: Silero takes another
        # ~150 ms to say so. Noisy audio never goes quiet here, and Silero still ends it.
        nonlocal finalized
        loud, quiet_since = False, None
        async for ev in audio:
            stream.push_frame(ev.frame)
            vad.push_frame(ev.frame)
            now = time.time()
            if np.abs(np.frombuffer(ev.frame.data, dtype=np.int16)).max() > 1000:
                quiet_since = None
                if not loud:
                    loud, finalized = True, False
                    ctrl.talking = True
                    ctrl.speech_onset = now
                    ctrl.log("mic_loud")
            elif loud:
                quiet_since = quiet_since or now
                if now - quiet_since >= 0.1:
                    loud = ctrl.talking = False
                    ctrl.log("mic_quiet", since=quiet_since)
                    stream.flush()
                    finalized = True

    async def finalize_on_silence() -> None:
        # Deepgram's own endpointing answers ~1 s after the user stops; a Finalize sent the
        # moment we hear silence gets the final transcript back in a few hundred ms.
        async for ev in vad:
            if ev.type == vad_events.VADEventType.START_OF_SPEECH:  # noisy audio never turns quiet-then-loud
                ctrl.speech_onset = max(ctrl.speech_onset, time.time() - ev.speech_duration)
            if ev.type == vad_events.VADEventType.END_OF_SPEECH:
                ctrl.log("vad_end", speech_s=round(ev.speech_duration, 2), finalized=finalized)
                if not finalized:
                    stream.flush()

    task = asyncio.create_task(pump_audio())
    vad_task = asyncio.create_task(finalize_on_silence())
    try:
        async for ev in stream:
            if ev.type in (stt.SpeechEventType.INTERIM_TRANSCRIPT, stt.SpeechEventType.FINAL_TRANSCRIPT):
                text = ev.alternatives[0].text if ev.alternatives else ""
                final = ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT
                if text:
                    ctrl.log("stt", text=text, final=final)
                    try:
                        await ctrl.on_transcript(text, final)
                    except Exception as e:  # one bad event must not end the instant route
                        ctrl.log("instant_error", error=str(e))
            elif ev.type == stt.SpeechEventType.END_OF_SPEECH:
                ctrl.log("stt_end_of_speech")
    finally:
        task.cancel()
        vad_task.cancel()


async def entrypoint(ctx: JobContext) -> None:
    # Test rooms ("t-...") get their scripted voice from the computer client itself, and a
    # stand-in for Claude Code so tests never spend on it (each job has its own process).
    voice_from = COMPUTER if ctx.room.name.startswith("t-") else "user"
    if voice_from == COMPUTER:
        os.environ["SKY_CLAUDE"] = os.path.join(os.path.dirname(__file__), "..", "tests", "fake_claude.py")
    log = EventLog(os.path.join(os.environ.get("SKY_LOG_DIR", "out/agent"), f"{ctx.room.name}.jsonl"))
    await ctx.connect()
    pump = ScreenPump(log)
    ctrl = Controller(ctx, log, pump)
    if url := os.environ.get("SKY_FAST_URL"):  # the executor's model server (scripts/fast_up.sh)
        ctrl.fast = FastExecutor(url, lambda lines, ts: ctrl.send(lines, "fast", frame_ts=ts), log)
    fast = ctrl.fast

    def on_track(track: rtc.Track, pub: rtc.RemoteTrackPublication, p: rtc.RemoteParticipant) -> None:
        if p.identity == COMPUTER and pub.source == rtc.TrackSource.SOURCE_SCREENSHARE:
            asyncio.create_task(_read_screen(track, pump, fast))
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
        elif ev["type"] == "user_input":
            ctrl.take_over()

    ctx.room.on("data_received", on_data)

    # Only after the handlers are on: the screen track is subscribed while this waits.
    if fast:
        try:
            await asyncio.wait_for(fast.warm(), 5)
            ctx.add_shutdown_callback(fast.close)
        except Exception as e:  # a stopped GPU leaves a dead URL behind; Gemini then acts alone
            log("fast_unreachable", url=url, error=repr(e))
            ctrl.fast = None
            await fast.close()

    llm = google.realtime.RealtimeModel(
        model=os.environ.get("SKY_MODEL", "gemini-4-live"),
        voice="Puck",
        temperature=0.4,
        image_encode_options=images.EncodeOptions(format="JPEG", quality=80),
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        # One act at a time: a second call decided before the first result lands can repeat it.
        tool_behavior=types.Behavior.BLOCKING,
        context_window_compression=types.ContextWindowCompressionConfig(
            trigger_tokens=100_000, sliding_window=types.SlidingWindow(target_tokens=60_000)
        ),
    )
    # No AEC warm-up: it feeds the model silence for the first 3 s the agent speaks, which
    # swallowed "No, wait. Search for Raspberry Pi" (T4). The voice page's browser mic cancels
    # echo itself, and the test mic is synthesized.
    session = AgentSession(llm=llm, video_sampler=None, aec_warmup_duration=None)
    ctrl.session = session

    @session.on("agent_state_changed")
    def _state(ev) -> None:
        log("agent_state", state=ev.new_state)
        ctrl.on_state(ev.new_state)

    @session.on("function_tools_executed")
    def _tools(ev) -> None:
        log("tools_executed", calls=[c.name for c in ev.function_calls])

    @session.on("conversation_item_added")
    def _item(ev) -> None:
        item = ev.item
        if getattr(item, "role", None) in ("user", "assistant"):
            log("say_" + item.role, text=getattr(item, "text_content", ""))
            if item.role == "assistant":
                ctrl.said = (ctrl.speaking_at, item.text_content or "")
            else:
                ctrl.on_user_turn()

    await session.start(
        agent=Sky(ctrl),
        room=ctx.room,
        room_options=room_io.RoomOptions(participant_identity=voice_from, video_input=False,
                                        close_on_disconnect=False),  # a page reload must not end the session
    )
    session.input.video = pump
    log("agent_ready", room=ctx.room.name, voice_from=voice_from, code=CODE)


async def _read_screen(track: rtc.Track, pump: ScreenPump, fast: FastExecutor | None) -> None:
    async for ev in rtc.VideoStream(track):
        md = getattr(ev, "metadata", None)
        ts = md.user_timestamp / 1e6 if md is not None and md.user_timestamp else time.time()
        pump.offer(ev.frame, ts)
        if fast:
            fast.offer(ev.frame, ts)


if __name__ == "__main__":
    # One local demo machine that other work keeps near 100% CPU: the server routes jobs by
    # (1 - load), and slow imports blew the 10 s process-init timeout, so rooms got no agent.
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, load_fnc=lambda *_: 0.0, load_threshold=float("inf"),
                              initialize_process_timeout=60, num_idle_processes=2,
                              port=0))  # a draining old worker keeps 8081 until its rooms end
