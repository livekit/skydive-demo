"""The text brain (SKY_BRAIN=text): Deepgram's streaming transcripts and the newest screen frame go to a
Gemini Flash text model, which decides while the user is still talking. Sky has no voice: its lines go
to the page as text.

The Controller (sky/agent.py) keeps the computer safe as with Gemini Live: it holds the computer while
the user talks, runs the instant grammar and stops, judges the user's yes for held steps and handles a
takeover. This brain stands in for the Live session it talks to (generate_reply, interrupt).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass

from google import genai
from google.genai import errors, types
from livekit.agents.utils import images

from . import agent, grammar

# Roy (12-20) wants a Gemini Flash model only. SKY_TEXT_MODEL goes before these.
# The Flash models this key serves (12-20 list), newest first, then the fastest lite ones.
FLASH = ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash")
DEBOUNCE_S = 0.3  # an interim transcript starts a decision at most this often
MAX_CALLS = 3  # model calls in flight; an interim waits for the next one beyond this
CONTINUES = 12  # decisions on results alone, with no new words, before the brain waits for the user
REPEAT_S = 15.0  # act lines that ran are not run again within this long; a do goal that runs is kept
# A breath inside a request whose first step already runs is no new utterance: a hold would cut that step off.
MID_REQUEST_S = 1.5
EARLY = {"open", "scroll", "back", "forward", "click", "wait"}  # what words still being spoken may start
TRANSCRIPTION = "lk.transcription"
JPEG = images.EncodeOptions(format="JPEG", quality=80)

SYSTEM = """You decide what Sky does. Sky operates the user's computer: a browser window, shown in the screenshot with its address bar at the top. You get what the user says as a live speech-to-text transcript, often while they are still speaking, a timeline of what happened, and the newest screen. Sky has no voice and does not chat: it acts.

Answer with one JSON decision. Kinds:
- "wait": nothing new to start: the request is not clear yet, what runs already covers it, or the request is done.
- "act" with "lines": commands that run once, in order, one action per line:
    click "visible label"   prefer this: the text, placeholder or name of a button, link or field
    click X Y               only without a label; X and Y are 0-1000 across and down the screenshot
    type "text"             types into the focused field
    press enter | press tab | press cmd+a | press escape
    scroll down 2 | scroll up 1
    open example.com        goes straight to a website, in the current tab
    back | forward | wait 500
  To pick from a dropdown, click the option's text directly. Never press enter in a dropdown.
{do}- "stop": the user wants the work on the screen to stop, in any words ("that's enough", "cancel that", "pause").
- "say" with "text": one short line shown to the user. Only a question they must answer, a short answer when they ask you something, or a problem you cannot get past. Never narration, never "okay" or "done".
- "delegate" with "task": the user wants something written or built (a script, a small program, a document): Claude Code does it in the background. Pass the request in their own words with every detail, and add "text": "Claude Code is on it." When the timeline says Claude Code finished, say in one or two sentences what it made and that the files are in Sky's delegate folder.
- "ignore": the words are not meant for Sky: the user talking to someone else ("Hey Sam, can you open the window?"), a podcast, video, TV or another person in the background (stories, past tense, ads, a host talking to listeners), thinking aloud, or small talk. Telling what someone did ("then I opened Wikipedia") is no request. A request to Sky asks it to do something on this computer, or asks about the screen.

Acting while the user speaks: "still speaking" means more words are coming. As soon as the words are clearly a request to Sky and its first step cannot change with the words still to come, start that step with act: for "Open Wikipedia and search for ...", open wikipedia.org as soon as you hear "Open Wikipedia and"; for a form, click its first field as soon as you know which it is. While they are still speaking only open, scroll, go back or forward, or click; leave typing (the words may go on), pressing, do, stop, say, delegate and ignore until they are done: wait instead. Never start a step on a story, narration or words to someone else. When the rest of the request changes the goal ("no, wait, search for X instead"), give the new step once they are done{replaces}. Never start again what already runs or already ran: when it covers what you hear, wait.

Rules:
- When the user names a website, go there with open (open wikipedia.org) and use that site's own search box. Never type into a search engine unless they ask for a web search.
- "Scroll down", "scroll up", "go back", "go forward", "page down", "page up" and "stop" said on their own run by themselves: wait.
- The computer holds back any step that would submit, send, buy, pay or delete until the user says yes, and Sky asks them by itself. So never ask for permission yourself: when the user asked for such a step, include it. When a question is out, their plain yes runs the step by itself and a no drops it: never act on a yes or a no. If their answer was neither (a question, "wait", "later"), answer what they asked in a few words, or say you will wait, and end with the same question.
- After a step, check the new screen: if the request is not done, give the next step; once the screen shows exactly what the user asked for, wait.
- If the user took over the mouse and keyboard or said stop, wait until they ask for something new.
- Notes in the timeline come from Sky's own machinery and were written for a voice assistant: follow the rules above on what to write."""

DO = """- "do" with "goal": hands the steps to the fast executor, which looks at every new frame and clicks and types at once. Prefer it for work on the screen. Anything with more than one step goes to one do, steps on a page not open yet included: 'Open calendar.google.com and click "Next week"'. Give concrete steps with the exact labels and text: 'Open wikipedia.org, click the "Search Wikipedia" box, type "WebRTC" and press enter'. Include a submit or send step when the user asked for it. For something that repeats until the user says stop (click X every time it appears) set "until_stopped": true and give the user's own words for what to click. Use act for a single command, or when do reports a problem it cannot get past.
"""


def schema(executor: bool) -> dict:
    kinds = ["wait", "act", "do", "stop", "say", "delegate", "ignore"]
    return {"type": "object", "required": ["kind"], "properties": {
        "kind": {"type": "string", "enum": kinds if executor else [k for k in kinds if k != "do"]},
        "lines": {"type": "array", "items": {"type": "string"}},
        "goal": {"type": "string"}, "until_stopped": {"type": "boolean"},
        "text": {"type": "string"}, "task": {"type": "string"}}}


def _rank(name: str) -> tuple:
    version = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return -float(version[1]) if version else 0.0, "lite" not in name, "preview" in name


class Flash:
    """The decision model: one Gemini Flash call, screen in, JSON out. Another model would go behind __call__."""

    def __init__(self, log, executor: bool) -> None:
        self.client = genai.Client(http_options=types.HttpOptions(timeout=10_000, api_version="v1beta"))  # v1 refuses a system instruction
        self.log = log
        self.names = list(dict.fromkeys(filter(None, (os.environ.get("SKY_TEXT_MODEL"), *FLASH))))
        self.served: list[str] | None = None
        # Gemini 2.5 Flash turns thinking off with a budget of 0, later ones may want a level instead.
        self.thinking = [types.ThinkingConfig(thinking_budget=0),
                         types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL), None]
        self.system = SYSTEM.replace("{do}", DO if executor else "").replace(
            "{replaces}", ": a new do replaces the running one" if executor else "")
        self.schema = schema(executor)

    async def __call__(self, prompt: str, jpeg: bytes | None = None) -> dict:
        parts = [types.Part.from_text(text=prompt)]
        if jpeg:
            parts.append(types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"))
        while True:
            name, thinking = self.names[0], self.thinking[0]
            config = types.GenerateContentConfig(
                system_instruction=self.system, temperature=0.2, max_output_tokens=1024,
                response_mime_type="application/json", response_json_schema=self.schema, thinking_config=thinking)
            try:
                r = await self.client.aio.models.generate_content(
                    model=name, contents=[types.Content(role="user", parts=parts)], config=config)
                return json.loads(r.text)
            except errors.ClientError as e:
                if e.code == 404:
                    await self._next_model(name)
                elif e.code == 400 and "thinking" in str(e).lower() and len(self.thinking) > 1:
                    if self.thinking[0] is thinking:
                        self.log("text_model_thinking", model=name, error=str(e)[:200])
                        self.thinking.pop(0)
                else:
                    raise

    async def _next_model(self, missing: str) -> None:
        if self.served is None:
            self.served = [m.name.removeprefix("models/") async for m in await self.client.aio.models.list()
                           if "generateContent" in (m.supported_actions or [])]
            self.log("text_model_list", missing=missing, served=self.served)
        if self.names[0] != missing:
            return  # a call in parallel moved on already
        self.names = [n for n in self.names[1:] if n in self.served] or sorted(
            (n for n in self.served if "flash" in n and not re.search(r"live|tts|image|audio", n)), key=_rank)
        if not self.names:
            raise RuntimeError(f"no Gemini Flash model served besides {missing}")

    async def warm(self) -> None:
        """Finds a served model and opens the connection before the user's first words."""
        t0 = time.time()
        try:
            d = await self("Warm-up: nothing has happened yet, and the screen is not shown.")
            self.log("text_model_ready", model=self.names[0], ms=round(1000 * (time.time() - t0)), decision=d)
        except Exception as e:
            self.log("text_model_failed", model=self.names[0], error=repr(e))


@dataclass
class Snap:
    """What a decision was made on."""
    heard: str  # the user's words of the open turn
    upto: int  # finals heard so far, counted since the start
    complete: bool  # the user was not in the middle of speaking
    at: float
    frame_ts: float = 0.0


class TextController(agent.Controller):
    """The Controller with the text brain in place of the Live session."""
    brain: TextBrain | None = None
    decided_on = 0.0  # capture time of the frame the brain's act was decided on

    async def send(self, lines, source, frame_ts=None, ok_id=None) -> dict:
        if source == "model" and frame_ts is None:
            frame_ts = self.decided_on
        return await super().send(lines, source, frame_ts, ok_id)

    def on_voice(self, loud: bool, at: float) -> None:
        if loud and not self.talking and self.brain and self.brain.mid_request(at):
            self.talking, self.speech_onset = True, at
            self.log("hold_skipped")
            return
        super().on_voice(loud, at)

    async def on_transcript(self, text: str, final: bool) -> None:
        await super().on_transcript(text, final)
        if self.brain:
            self.brain.heard(text, final)


class TextBrain:
    def __init__(self, ctrl: TextController, model, voice_from: str) -> None:
        self.ctrl, self.model, self.voice_from, self.log = ctrl, model, voice_from, ctrl.log
        self.timeline: deque[tuple[float, str]] = deque(maxlen=24)
        self.turn: list[str] = []  # the finals of what the user says now, not decided on as a whole yet
        self.closed = 0  # finals moved from the turn to the timeline, counted since the start
        self.judged = 0  # finals that a decision applied so far covered
        self.interim = ""
        self.seq = self.applied = 0
        self.calls = self.continues = 0
        self.next_at = 0.0
        self.timer: asyncio.TimerHandle | None = None
        self.decided = ""  # the words the last decision was started on
        self.queued: tuple[str, dict, Snap] | None = None  # the newest step waiting for the computer
        self.slot: asyncio.Task | None = None
        self.step = ""  # the last step started
        self.ran: tuple[list[str], float] = ([], 0.0)  # the last act lines that ran, and when
        self.early = False  # a step started from words of the open turn
        self.answering: dict | None = None
        self.segment = uuid.uuid4().hex[:12]
        self.jpeg = (0.0, b"")

    # --- what the Controller calls on its session

    def generate_reply(self, instructions: str) -> None:
        self.note("note: " + instructions)
        c = self.ctrl
        if c.pending and not c.pending["asked"]:
            asyncio.create_task(self.ask(again=instructions.startswith("The user said yes, but it did not run")))
        else:
            self._start("note")

    def interrupt(self) -> None:
        self.applied = self.seq  # decisions in flight were about the time before the stop
        self.queued, self.ran = None, ([], 0.0)
        if self.slot:
            self.slot.cancel()
        self._close(self._upto(), "the user, before the stop")
        self.interim = ""
        self.note("everything on the screen was stopped (the user said stop or pressed Esc twice)")

    # --- the user's words

    def heard(self, text: str, final: bool) -> None:
        c = self.ctrl
        self._show_user(text, final)
        if c.paused and (c.speech_onset <= c.stopped_at or not final):
            return  # the stop's own words, or new ones before their final lifts the stop
        if final:
            self.turn.append(text)
            self.interim, self.continues = "", 0
        else:
            self.interim = text
        if (p := c.pending) and c.speech_onset > p["asked"] > 0:
            # The Controller judges the answer to its question first.
            if final and self.answering is not p:
                self.answering = p
                asyncio.create_task(self._after_answer(p))
            return
        if grammar.match(self._words()):
            if final:  # the instant route ran it
                self._close(self._upto(), "the user (an instant command, run by itself)")
            return
        if final:
            self._start("final")
        elif self.timer is None:
            self.timer = asyncio.get_running_loop().call_later(
                max(DEBOUNCE_S, self.next_at - time.time()), self._start, "interim")

    def mid_request(self, at: float) -> bool:
        """More words of a sentence a step already started from: no final transcript closed it yet."""
        c = self.ctrl
        return self.early and c.interim_at > c.final_at and at - c.interim_at < MID_REQUEST_S

    async def _after_answer(self, p: dict) -> None:
        c = self.ctrl
        while c.pending is p and p["heard"]:
            await asyncio.sleep(0.05)
        self.answering = None
        if p.get("ran"):  # their yes: the step ran, and its result comes as a note
            self._close(self._upto(), "the user (their yes to the question)")
        elif self.turn:
            self._start("final")

    def _words(self) -> str:
        return " ".join(self.turn + [self.interim]).strip()

    def _upto(self) -> int:
        return self.closed + len(self.turn)

    def _close(self, upto: int, who: str = "the user") -> None:
        n = max(0, upto - self.closed)
        words = " ".join(self.turn[:n])
        del self.turn[:n]
        self.closed += n
        self.judged = max(self.judged, self.closed)
        self.early = False
        if words:
            self.note(f'{who}: "{words}"')

    # --- decisions

    def _start(self, why: str) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None
        words = self._words()
        if why == "interim" and (self.calls >= MAX_CALLS or self.ctrl.paused or words == self.decided):
            return
        if why in ("note", "result"):
            self.continues += 1
            if self.continues > CONTINUES:
                self.log("brain_rests")
                return
        self.seq += 1
        self.next_at, self.decided = time.time() + DEBOUNCE_S, words
        asyncio.create_task(self._decide(self.seq, why))

    async def _decide(self, seq: int, why: str, retry: bool = False) -> None:
        c = self.ctrl
        if self.interim and c.interim_at > c.final_at and c.heard_all(agent.FINAL_WAIT_S):
            self.interim = ""  # Deepgram drops a final with no words in it ("Uh"): its interim never ends
        snap = Snap(self._words(), self._upto(), not self.interim and not c.talking, time.time())
        jpeg, snap.frame_ts = await self._frame()
        prompt = self._prompt(snap)
        self.calls += 1
        t0 = time.time()
        try:
            d = await self.model(prompt, jpeg)
        except Exception as e:
            d = None
            self.log("brain_error", seq=seq, why=why, error=repr(e))
        finally:
            self.calls -= 1
        if d is None:
            if why == "interim" or seq != self.seq:
                return  # newer words get their own decision
            if not retry:
                self.seq += 1
                await self._decide(self.seq, why, retry=True)
            elif snap.heard and snap.complete:
                self._close(snap.upto)
                await self.say("Sorry, that did not get through. Please say it again.")
            return
        self.log("brain_decision", seq=seq, why=why, ms=round(1000 * (time.time() - t0)), heard=snap.heard,
                 complete=snap.complete, frame_ts=snap.frame_ts, decision=d)
        if seq <= self.applied:
            return
        self.applied, self.judged = seq, max(self.judged, snap.upto)
        await self._apply(seq, d, snap)

    async def _frame(self) -> tuple[bytes | None, float]:
        pump = self.ctrl.pump
        frame, ts = pump.latest, pump.latest_capture
        if frame is None:
            return None, 0.0
        if self.jpeg[0] != ts:
            self.jpeg = (ts, await asyncio.to_thread(images.encode, frame, JPEG))
        return self.jpeg[1], ts

    def _prompt(self, snap: Snap) -> str:
        now = time.time()
        past = [f"- {now - t:.0f} s ago, {what}" for t, what in self.timeline] or ["- nothing yet"]
        user = (f'The user, {"done speaking" if snap.complete else "still speaking"}: "{snap.heard}"' if snap.heard
                else "The user says nothing new.")
        return "\n".join(["Timeline, oldest first:", *past, "", "Now: " + self._status(), user, "The newest screen:"])

    def _status(self) -> str:
        c = self.ctrl
        if c.paused:
            return "everything on the screen is stopped; nothing runs until the user asks for something new."
        if c.held_at:
            return "the user took over the mouse and keyboard; nothing runs until they ask for something new."
        parts = []
        if c.pending:
            parts.append(f'a question is out: "Should I {c.pending["ask"]}?"; the step runs by itself on their plain yes')
        if self.queued:
            parts.append(f"about to start: {self.queued[0]} {self._what(*self.queued[:2])}")
        if c.acting:  # only ever the last step started
            parts.append("an act is running: " + self.step)
        if c.fast and c.fast.busy:
            parts.append(f'the executor works on "{c.fast.goal}"')
        return "; ".join(parts) + "." if parts else "nothing runs on the screen."

    async def _apply(self, seq: int, d: dict, snap: Snap) -> None:
        c = self.ctrl
        kind, text = d.get("kind"), (d.get("text") or "").strip()
        step = kind == "do" and d.get("goal") or kind == "act" and d.get("lines")
        if not snap.complete:
            if kind == "act" and step and all(line.split(" ", 1)[0].lower() in EARLY for line in d["lines"]):
                self.early = True
                self._queue(kind, d, snap)
            return
        self._close(snap.upto, "not for Sky, ignored" if kind == "ignore" else "the user")
        if kind in ("wait", "ignore"):
            if snap.heard:
                await self._resume(seq)
        elif step:
            self._queue(kind, d, snap)
        elif kind == "stop":
            self.queued = None
            self.note("you: stop")
            await c.stop_tool()
        elif kind == "delegate":
            self.note(f'you: delegate "{d.get("task") or snap.heard}"')
            c.hand_off(d.get("task") or snap.heard)
            if text:
                await self.say(text)
        elif kind == "say" and text:
            await self.say(text)
        if c.pending and not c.pending["asked"]:
            await self.ask()

    async def _resume(self, seq: int) -> None:
        """Words that change nothing: the one-off goal the executor paused over them goes on now, not RESUME_S later."""
        c = self.ctrl
        while c.hearing:
            await asyncio.sleep(0.02)
        if self.applied != seq or self._words():
            return  # newer words decide
        if c.fast and c.fast.busy and not (c.waiting or c.paused or c.held_at or self.queued):
            c.fast.resume()

    def _queue(self, kind: str, d: dict, snap: Snap) -> None:
        self.queued = (kind, d, snap)
        if not self.slot or self.slot.done():
            self.slot = asyncio.create_task(self._run_queued())

    async def _run_queued(self) -> None:
        """One step at a time, the newest decision's. None while the computer is held for the user's words, nor
        while words they finished since (a final transcript) wait for a decision: "No, wait. Search for X" came in
        while the step for their first request waited for its act, which the hold let go before X was decided (T4)."""
        c = self.ctrl
        while self.queued:
            while self.queued and not self._may_run(self.queued[2]):
                await asyncio.sleep(0.02)
            if not self.queued:
                return
            (kind, d, snap), self.queued = self.queued, None
            if snap.at < c.input_at:
                self.log("brain_dropped", step=kind, why="the user took over after it was decided")
                continue
            try:
                await self._execute(kind, d, snap.frame_ts)
            except Exception as e:  # a computer gone for a moment (a page reload) must not end the brain's steps
                self.log("brain_step_failed", error=repr(e))
                self.note(f"you: {kind} {self._what(kind, d)} → failed: {e!r}")

    def _may_run(self, snap: Snap) -> bool:
        """Once the user's words are in and decided on. After "Hold on." or "No, wait." only a step decided on all
        their words, those included: the model's "wait" to them would let a step from before them go."""
        c = self.ctrl
        if c.hearing or self.judged < self._upto():
            return False
        return not c.waiting or snap.complete and snap.upto == self._upto()

    async def _execute(self, kind: str, d: dict, frame_ts: float) -> None:
        c = self.ctrl
        if kind == "do" and c.fast and c.fast.busy and c.fast.goal == d["goal"]:
            self.log("brain_repeat", step=kind, what=d["goal"])
            if not (c.waiting or c.paused or c.held_at):
                c.fast.resume()  # paused over words that turned out to change nothing
            return
        if kind == "act" and self.ran[0] == d["lines"] and self.ran[1] > max(time.time() - REPEAT_S, c.input_at):
            self.log("brain_repeat", step=kind, what=d["lines"])
            return
        self.step, c.decided_on = self._what(kind, d), frame_ts
        if kind == "do":
            out = await c.do(d["goal"], bool(d.get("until_stopped")))
            self.note(f"you: do {self.step}" + ("" if out == agent.DO_STARTED else f" → {out}"))
        else:
            out = await c.act(d["lines"])
            self.note(f"you: act {self.step} → {out}")
            if out.startswith("ok"):
                self.ran = (d["lines"], time.time())
        if c.pending and not c.pending["asked"]:
            await self.ask()
        elif kind == "act" and out.startswith(("ok", "error", "Cut off", "Not run, bad")):
            t = time.time()
            while c.pump.latest_capture <= t and time.time() - t < 1:  # the next decision sees what it did
                await asyncio.sleep(0.03)
            if not self.queued:
                self._start("result")

    @staticmethod
    def _what(kind: str, d: dict) -> str:
        return f'"{d["goal"]}"' if kind == "do" else json.dumps(d["lines"])

    # --- what the user sees

    async def ask(self, again: bool = False) -> None:
        if p := self.ctrl.pending:  # a stop may have dropped it since
            await self.say(("It did not run yet. " if again else "") + f"Should I {p['ask']}?")

    async def say(self, text: str) -> None:
        c = self.ctrl
        self.log("agent_state", state="speaking")
        c.on_state("speaking")  # marks the Controller's question as asked
        c.said = (c.speaking_at, text)
        self.log("say_assistant", text=text)
        c.state, c.state_at = "listening", time.time()  # set, not on_state: the Live session's nudges stay off
        self.log("agent_state", state="listening")
        self.note(f'you wrote: "{text}"')
        try:
            await c.ctx.room.local_participant.send_text(text, topic=TRANSCRIPTION, attributes={
                "lk.segment_id": uuid.uuid4().hex[:12], "lk.transcription_final": "true"})
        except Exception as e:
            self.log("say_failed", error=repr(e))

    def _show_user(self, text: str, final: bool) -> None:
        asyncio.create_task(self._send_user(text, final, self.segment))
        if final:
            self.segment = uuid.uuid4().hex[:12]

    async def _send_user(self, text: str, final: bool, segment: str) -> None:
        try:
            w = await self.ctrl.ctx.room.local_participant.stream_text(
                topic=TRANSCRIPTION, sender_identity=self.voice_from,
                attributes={"lk.segment_id": segment, "lk.transcription_final": str(final).lower()})
            await w.write(text)
            await w.aclose()
        except Exception as e:
            self.log("show_user_failed", error=repr(e))

    def note(self, what: str) -> None:
        self.timeline.append((time.time(), what))


async def start(ctrl: TextController, voice_from: str) -> None:
    model = Flash(ctrl.log, executor=ctrl.fast is not None)
    ctrl.brain = ctrl.session = TextBrain(ctrl, model, voice_from)
    ctrl.log("brain", brain="text", model=model.names[0], code=os.path.getmtime(__file__))
    asyncio.create_task(model.warm())
