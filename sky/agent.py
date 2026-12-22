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
from livekit.agents import Agent, AgentSession, JobContext, WorkerOptions, cli, function_tool, inference, stt
from livekit.agents import vad as vad_events
from livekit.agents.utils import images
from livekit.agents.voice import io as vio
from livekit.agents.voice import room_io
from livekit.plugins import deepgram, google, silero

from . import delegate, grammar, marks
from .fast import FastExecutor, server_url
from .log import EventLog
from .routes import resolve
from .protocol import RPC_ACT, RPC_ELEMENTS, RPC_HOLD, RPC_SHOW, RPC_STOP, TOPIC_EVENTS, parse_line
from .turn import RECHECK_S, TurnDetector

COMPUTER = "computer"
BASE_FPS = float(os.environ.get("SKY_BASE_FPS", "1"))
BURST_FPS = float(os.environ.get("SKY_BURST_FPS", "3"))
BURST_S = 2.0
REACTION_S = float(os.environ.get("SKY_REACTION_S", "0.5"))
VAD_SILENCE_S = float(os.environ.get("SKY_VAD_SILENCE_S", "0.1"))
# Roy (12-20): Skydive does not talk, and talking slows Sky down. SKY_SPEAK=1 gives it its voice back.
SPEAK = os.environ.get("SKY_SPEAK") == "1"
# A one-off executor goal holds its next command while the user talks, until Gemini has had this
# long after their last words to replace it: at 2.5 s the old plan ran on once (T4); Gemini's new
# goal came 1.2-2 s after the correction in 58 of 67 T4 runs, at most 6.7 s.
RESUME_S = 7.0
# "Yes, but wait.": Deepgram sends "Yes." and "But wait." as two finals, the second up to 0.36 s
# after the user went quiet, so the answer is all they say until they have been quiet this long and
# the last words' transcript is in. "Yes." 0.9 s "Actually, no, wait." is 1.17 s of quiet at the mic
# here; at 0.7 s it submitted (verify4, 2 of 2).
ANSWER_QUIET_S = 1.5
# Deepgram sends nothing back for a flush with no words in it (a cough), so a missing final counts
# as in after this long.
FINAL_WAIT_S = 1.0
# The user starting to talk while something runs on the screen holds the computer until their words
# are in: "Stop." comes from Deepgram 0.22-0.42 s after its audible end, too late for the 300 ms stop
# bar (verify3), and a stop must win over the next click. Taken only after 0.5 s of quiet, it was not
# taken again for "Stop." 0.4 s after "Hold on." (verify4: a click during "Stop.", 4 of 4).
HOLD_QUIET_S = 0.2
# "No." 0.5 s "Stop.": after words that may lead into a stop, let go only after this much quiet (verify5: let go
# between the words 6 of 6, a click in the gap 2 of 6).
LEAD_IN_QUIET_S = 1.0
# The mouse moved while the user was mid-sentence: the rest of that sentence is no new request, so the takeover holds
# until they speak after this much quiet (verify8 v8take: the sentence's next breath released it, then Sky typed).
TAKEOVER_GAP_S = 1.0
# A question that comes while the user is still giving the request (they spoke this recently before it): their answer
# is all they say until this much quiet, so a filler "Okay." before the rest of the dictation is no yes (verify8 v8okay).
MID_ASK_S = 2.5
# The computer lets a hold go after 3 s by itself, in case the agent died mid-sentence: while the user talks
# or has us wait, it is sent again this often.
HOLD_RENEW_S = 2.0
CODE = os.path.getmtime(__file__)  # logged so a run shows which version of this file it ran

INSTRUCTIONS = """You are Sky, a voice assistant that operates the user's computer. You hear the user live and see their screen as a video (the newest frame is the current screen; a browser window with its address bar at the top).

Act with the `act` tool as soon as the request is clear, even before the user finishes speaking. Harmless steps need no permission. Put every step you can name in one call, also the steps on a page you are about to open: for "open my calendar and show me next week", one act with `open calendar.google.com` and `click "Next week"`. Do not stop to talk between steps; speak once, after the last one. After acting, look at the next frames to check the result and continue until the task is done. Before you call it done, check that the screen shows exactly what the user asked for (the date, the page, the item); if it does not, keep going.

When the user names a website, go there with `open` (for example: open wikipedia.org) and use that site's own search box. `open` loads it in the current tab: never press cmd+t or ctrl+t for a new tab. Never type into a search engine unless the user asks for a web search.

Never say you are doing something without calling `act` or `do` for it in the same turn.

When the user asks you to write or build something, such as a script, a small program or a document, do not do it on the screen: hand it to Claude Code with the `delegate` tool, passing the request in the user's own words with every detail they gave. It works in the background: say in a few words that Claude Code is on it, then keep helping the user with anything else. You will be told when it is done; then tell the user in a sentence or two what it made.

Command lines for `act`, one action per line:
  click #12                  best: element 12 of the newest element list
  click "visible label"      the text, placeholder or name of a button, link or field
  click X Y                  only for what no list has and nothing names; X and Y are 0-1000 across and down the frame
  type "text"                types into the focused field; type "text" into #3 clicks field 3 first
  press enter | press tab | press cmd+a | press escape
  scroll down 2 | scroll up 1 #12   use an element inside the requested pane
  open example.com           go straight to a website
  back | forward | wait 500
To pick from a dropdown, click the option's text directly, e.g. click "Training". Never press enter in a dropdown.
The frames you see are small and come about once a second, so do not guess places from them. Every act result ends with the element list of the screen after it, one line per thing to click or type into: #id, role, name (none for an icon) and its middle X,Y; `look` gives you the list now. Click by the id: for "show me December 1", find the month's arrow or the date in the list and click its id.

Rules:
- The user's simple commands "scroll down", "scroll up", "go back" and "go forward" are executed automatically. Never call act or do for them; just continue.
- When the user wants the work on the screen to stop, in any words ("stop", "that's enough", "cancel that", "pause"), call `stop` at once. Never say you stopped or will stop without calling `stop` first.
- If the user corrects you mid-task, drop the old plan immediately and follow the new instruction.
- The computer holds back any step that would submit a form, send a message, buy, pay or delete until the user says yes out loud. So never ask for permission yourself: when the user asked for such a step, call act or do for it. When a result asks for the user's OK, ask them the question it gives, word for word, and wait. Only a plain yes runs it, by itself, and you will be told; never call act or do for it again, and until you are told, say at most "Okay.": not that it is being done ("submitting now") or done, since the computer may still refuse it. Anything else ("yes, but wait", "hold on", "later", a question) runs nothing: answer what they asked in a few words, or say you will wait, and ask the question once more in one short sentence.
- If a result says the user took over or said stop, do nothing until the user asks again.
- Speak briefly: a few words to confirm what you are doing. Never read out coordinates or URLs."""

SILENT = """Nobody hears you: what you say only shows as one line of text on the user's screen, and every word costs time. While you work, write nothing: no narration, no "okay", no "done". Write only a question the user must answer (the one a result gives you, word for word), a short answer when the user asks you something, or a problem you cannot get past. Wherever these instructions say say, tell or speak, that is what they mean."""


# Only when the executor's model server answers at the start of the session.
DO_INSTRUCTIONS = """

An element listed without a name is an icon: click it by what it looks like, e.g. click "the scissors icon", and the computer finds it on the screen.

For work on the screen, prefer `do`: it hands the steps to a fast executor that looks at every new frame and clicks and types at once. Give it concrete steps with the exact labels and text, for example do('Open wikipedia.org, click the "Search Wikipedia" box, type "WebRTC" and press enter') or do('Type "Grace Hopper" into "Name", type "grace@example.org" into "Email", pick "Workshop" in "Session" and click "Register"'). Include a submit or send step whenever the user asked for it: the computer holds it for their yes. For something that repeats until the user says stop, such as clicking a button every time it appears, set until_stopped=true and pass the user's own words (a click request in so many words is already running when you hear it; your do keeps it going) for what to click, with every kind of thing they named (for example "the blue button", or "every Accept button or Retry link"), not the text it shows right now, which may change. Anything with more than one step goes to one `do`, the opening step included, for example do('Open calendar.google.com and click "Next week"'). Use `act` only for a request that is a single command, or when `do` reports a problem it cannot get past; `act` runs its lines once, so never use it for something that repeats. For a correction, call `do` again with the new steps: it replaces the running ones. While the user talks, the executor waits; if they did not change the request, it goes on by itself a few seconds later (after "hold on" or "wait", once they say more)."""
DO_STARTED = ("The executor is on it in the background; you will be told when it is done or stops. "
              "If you have not told the user yet, tell them in a few words.")
# Results of a goal the executor could not get on with: sent again as it was, it ends the same way.
STUCK = ("stuck:", "stopped: nothing to do")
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
# An answer runs a held step only when all of it is a plain yes: "Okay, hold on.", "Do it later." or
# "Can you confirm the email first?" each ran it when any yes-word counted (verify3: 12 of 16).
# "now" only after a step ("Do it now."): "Right now" and "Okay now" are no go-ahead.
_YES = (r"(yes|yeah|yep|yup|sure|sure thing|ok|okay|alright|all right|please|absolutely|definitely|certainly|"
        r"of course|sounds good|correct|fine|confirmed|why not|i m sure|i am sure|that s (right|correct|fine)|"
        r"((go|go ahead|go on|go for it|do it|please do|proceed|confirm|"
        r"(submit|send|delete|buy|pay|book|order|post|place|confirm|click|run|do) "
        r"(it|that|this|them|the (form|message|email|order|payment|post|registration)))( now)?))")
# "Right" only before a yes: "Yeah right." is a no.
PLAIN_YES = re.compile(rf"((uh|um|er|hmm|great|perfect|cool|no problem|right) )*({_YES}|uh huh|mm hmm|mhm)( (and )?{_YES})*")
# "Yes, thanks.", "Yes, merge it.": a plain yes with thanks after it, or the held step's own words (verify5: 7 of 7 ran
# nothing). "Yes, send the other one." and "Yes, go ahead and cancel it." are none.
_THANKS = re.compile(r"( (thanks|thank you|thanks a lot|thank you very much|please|you can))+$")
_OBJECT = {"it", "that", "this", "them", "the", "a", "to", "now"}


def plain_yes(heard: str, ask: str) -> bool:
    t = _THANKS.sub("", heard)
    if PLAIN_YES.fullmatch(t):
        return True
    label = set(grammar.normalize(m[1]).split()) if (m := re.search(r'"([^"]+)"', ask)) else set()
    words = t.split()
    for i in range(1, len(words)):
        tail = set(words[i + (words[i] == "and"):])
        if tail and tail <= label | _OBJECT and tail & label - _OBJECT and PLAIN_YES.fullmatch(" ".join(words[:i])):
            return True
    return False


NO = re.compile(r"\b(no|nope|nah|not|don t|dont|never|cancel|stop|forget it|never mind|leave it)\b")
NUDGE = ("If the user's request is not finished, call act or do for the next step now. If it is finished, "
         "say so in a few words.")


class Controller:
    # What the mic and Deepgram last did. Class defaults, so a Controller built without __init__
    # (out/verify3/answer_probe.py) hears a user who said everything long ago.
    quiet_at = 0.0  # the user went quiet
    flushed_at = 0.0  # their last words went to Deepgram for a final transcript
    final_at = interim_at = 0.0  # the last final and interim transcript came
    hearing = 0.0  # the computer is held while the user talks since then (0: not held)
    held_since = 0.0  # the last such hold began
    held_mid = False  # the user took over in the middle of a sentence: its rest does not release the takeover
    hold_heard = ""  # the final transcripts heard during it
    old_final_by = 0.0  # the final of words said before the hold may still come until then
    telling = False  # the hold began in the breath after a words-started request's last words
    more_words = False  # its words turned out to be more of that request
    waiting = False  # the user asked to wait ("Hold on."): the executor and the computer do until they say more
    words_goal_at = 0.0  # a repeating goal started from the user's words, not yet taken up by Gemini
    desktop = False  # the computer is the Mac's desktop, not a browser of its own
    state = ""
    turn_detector = False  # runs the end-of-turn model at each pause of the user's (the text brain's fast path)
    stuck = ("", "", 0.0)  # the last goal the executor ended stuck: (goal, result, when)

    def __init__(self, ctx: JobContext, log: EventLog, pump: ScreenPump) -> None:
        self.ctx, self.log, self.pump = ctx, log, pump
        self.routes = resolve(log)
        self.session: AgentSession | None = None
        self.paused = False
        self.instant: tuple[set[str], float] = (set(), 0.0)
        self.instant_confirmed = False  # the final transcript was exactly the instant phrase
        self.utterance = ""
        self.navigation: list[str] | None = None
        self.turn_end = 0.0
        self.stopped_at = 0.0
        self.speech_onset = 0.0  # when the agent last heard the user start speaking
        self.talking = False  # the user's mic is loud right now
        self.input_at = 0.0  # the user's last mouse/keyboard input on the computer
        self.last_act_at = 0.0
        self.state, self.state_at, self.speaking_at = "", 0.0, 0.0
        self.acting, self.result = False, (0.0, "")  # (time, status) of the last model act
        self.said = (0.0, "")  # (start, text) of the model's last utterance
        self.board = marks.Board()
        self.nudged_at = 0.0
        self.fast: FastExecutor | None = None
        self.doing: asyncio.Task | None = None  # the executor's run for the latest do
        self.held_at = 0.0  # when the user took over the mouse/keyboard; 0 once they spoke again
        # A step the computer held back for the user's OK: {ok_id, lines, ask, source, frame_ts, at, asked}
        self.pending: dict | None = None
        self.declined: dict[str, float] = {}  # a held step's ask -> when the user turned it down or it was left out
        self.ok_done = (0.0, [], "")  # (time, lines, result) of the last step run on the user's yes
        self.words: list[str] = []  # the final transcripts of the request a words-started goal came from
        self.words_at = 0.0  # the last of its words came
        self.listed = ""  # the newest element list from the computer

    async def send(self, lines: list[str], source: str, frame_ts: float | None = None, ok_id: str | None = None) -> dict:
        if self.held_at and source != "instant":  # a decision made before the takeover reached us
            self.log("cmd_held", lines=lines, source=source)
            return {"status": "nack", "results": ["not run: " + TAKEN_OVER], "timing": {}}
        if source == "fast" and self.words_goal_at and (self.talking or self.interim_at > self.final_at) \
                and any(re.fullmatch(r"click \d+ \d+", line) for line in lines):
            # Half a request ("Keep clicking every small") got the status counter clicked by its points.
            self.log("cmd_too_early", lines=lines)
            return {"status": "error", "results": ["failed: nothing clicked: the user is still saying what to click"],
                    "timing": {}}
        if source == "model" and self.hearing:  # Gemini acts while the user talks: their words come first
            await self._heard()
            if self.paused:
                return {"status": "nack", "results": ["not run: the user said stop"], "timing": {}}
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
        if out["status"] == "nack" and self.held_since > ready and not self.held_at:
            # Cut off by the hold while the user talked: if their words were no stop, nothing is wrong.
            await self._heard()
            if not self.paused:
                out["status"] = "held"
        if out["status"] == "needs_ok":
            self.pending = {"ok_id": out["ok_id"], "lines": lines, "ask": out.get("ask") or out["results"][-1],
                            "source": source, "frame_ts": frame_ts, "at": time.time(), "asked": 0.0,
                            "heard": "", "tries": 0}
            self.log("ok_pending", ok_id=self.pending["ok_id"], ask=self.pending["ask"])
        return out

    mic: rtc.Track | None = None
    listener: asyncio.Task | None = None

    def listen(self, track: rtc.Track | None) -> None:
        if self.mic is track and self.listener and not self.listener.done():
            return
        self.log("mic_change", old=self.mic and self.mic.sid, new=track and track.sid)
        if self.listener:
            self.listener.cancel()
            self.on_voice(False, time.time())
        self.mic = track
        self.listener = asyncio.create_task(_instant_stt(self, track)) if track else None

    def on_voice(self, loud: bool, at: float) -> None:
        """The user's mic went loud or quiet (by level, or by Silero on audio too noisy for that)."""
        if loud == self.talking:
            return
        self.talking = loud
        if not loud:
            self.quiet_at = at
            if self.navigation:
                self._navigate()
            return
        gap, self.speech_onset = at - self.quiet_at, at
        ended = self.turn_end >= self.quiet_at if self.turn_detector else gap >= HOLD_QUIET_S
        if ended:
            self.utterance = ""
        self.navigation = None
        if gap >= TAKEOVER_GAP_S:
            self.held_mid = False
        busy = (self.fast and self.fast.busy) or self.acting
        if busy and not (self.hearing or self.paused or self.held_at):
            self.hearing = self.held_since = at
            self.hold_heard = ""
            self.old_final_by = self.flushed_at + FINAL_WAIT_S if self.final_at < self.flushed_at else 0.0
            # Held too right after a repeating request, before Gemini's do (0.9-1.7 s later): "Stop." there got a
            # click in 0.42 s after it (verify5, 2 of 10). If it is the request's next sentence, its first words let go.
            self.telling, self.more_words = bool(self.words_goal_at and at - self.words_at < 1.5), False
            if self.fast:
                self.fast.pause()
            self.log("hold", gap=round(gap, 2))
            asyncio.get_running_loop().call_later(HOLD_RENEW_S, self._keep_held)
            asyncio.create_task(self._hold_rpc("on"))
            asyncio.create_task(self._release_when_heard(at))

    def on_turn(self, ended: bool, p: float, ms: float, at: float) -> None:
        """The end-of-turn model's verdict on the pause that began at `at`."""
        self.log("eot", ended=ended, p=round(p, 3), ms=round(ms, 1), at=at)
        if ended:
            self.turn_end = at
            self._navigate()

    def heard_all(self, quiet_s: float) -> bool:
        """The user has been quiet for quiet_s and the transcript of their last words is in."""
        quiet = time.time() - self.quiet_at
        return (not self.talking and quiet >= quiet_s
                and (self.final_at >= max(self.flushed_at, self.interim_at) or quiet >= FINAL_WAIT_S))

    async def _heard(self) -> None:
        while self.hearing:
            await asyncio.sleep(0.02)

    async def _release_when_heard(self, at: float) -> None:
        while self.hearing == at and not self.more_words and not self.heard_all(
                LEAD_IN_QUIET_S if grammar.lead_in(self.hold_heard) else HOLD_QUIET_S):
            await asyncio.sleep(0.02)
        if self.hearing != at:
            return  # their words were a stop
        self.hearing = 0.0
        words = max(self.final_at, self.interim_at) >= at
        if grammar.asks_to_wait(self.hold_heard) or (self.waiting and not words):
            # "Hold on." … "Stop.": let go after "Hold on.", the executor clicked during "Stop." (verify4, 4 of 4).
            # The computer stays held until their next words (a cough is none), Gemini's next step or a stop.
            self.log("hold_kept", heard=self.hold_heard)
            self.waiting = True
            return
        self.waiting = False
        await self._hold_rpc("off")
        if self.hearing:
            return  # they spoke again meanwhile: that hold decides
        self.log("hold_released")
        # A repeating goal, or one the user only coughed over, goes on; a one-off goal they talked over
        # waits for Gemini's new one, or RESUME_S.
        if self.fast and (self.fast.repeat or not words):
            self.fast.resume()
        else:
            asyncio.create_task(self._resume_after(self.speech_onset, self.final_at))

    def _keep_held(self) -> None:
        if self.hearing or self.waiting:
            asyncio.create_task(self._hold_rpc("on"))
            asyncio.get_running_loop().call_later(HOLD_RENEW_S, self._keep_held)

    async def _end_wait(self) -> None:
        if self.waiting:
            self.waiting = False
            await self._hold_rpc("off")

    async def _hold_rpc(self, on: str) -> None:
        try:
            await self.ctx.room.local_participant.perform_rpc(
                destination_identity=COMPUTER, method=RPC_HOLD, payload=on, response_timeout=2)
        except Exception as e:  # a computer without holds still gets the stop itself
            self.log("hold_rpc_failed", error=str(e))

    async def elements(self) -> str:
        """The computer's element list now, or "" from a computer that cannot list (an older client)."""
        try:
            self.listed = await self.ctx.room.local_participant.perform_rpc(
                destination_identity=COMPUTER, method=RPC_ELEMENTS, payload="", response_timeout=3)
        except Exception as e:
            self.log("elements_failed", error=str(e))
            return ""
        return self.listed

    async def show(self, items: list, clear: list) -> str:
        """Draws on the screen or clears drawings (computer.show): what was drawn, by id, so it can be cleared later."""
        self.log("show_sent", items=items, clear=clear)
        try:
            out = json.loads(await self.ctx.room.local_participant.perform_rpc(
                destination_identity=COMPUTER, method=RPC_SHOW, payload=json.dumps({"items": items, "clear": clear}),
                response_timeout=5))
        except Exception as e:
            self.log("show_failed", error=str(e))
            return f"failed: {e}"
        self.log("show_result", **out)
        if "caption" in out["cleared"] or "all" in out["cleared"]:
            self.board.line = None
        said = [f"drawn: {', '.join(out['shown'])}"] if out["shown"] else []
        if out["cleared"]:
            said.append(f"cleared: {', '.join(out['cleared'])}")
        return "; ".join(said + out["errors"]) or "nothing drawn or cleared"

    async def on_screen(self) -> str:
        listed = await self.elements()
        return f"\nOn the screen now (click #id):\n{listed}" if listed else ""

    def ask_user(self) -> str:
        return (f"Not run yet: it needs the user's OK. Ask them exactly: \"Should I {self.pending['ask']}?\" and wait. "
                "If they say yes, say only \"Okay.\" and nothing more: it runs by itself and you will be told the result; "
                "do not call act or do for it.")

    def take_over(self) -> None:
        """The user moved the mouse or typed: everything the agent started on the screen stops, and
        no model or executor command runs until the user speaks again."""
        self.input_at = time.time()
        if self.held_at:
            return
        self.held_at = self.input_at
        self.held_mid = self.talking or self.input_at - self.quiet_at < TAKEOVER_GAP_S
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
        if self.words_goal_at and self.fast.busy:
            return ("Not run: the executor already does the user's repeating request. Call do with until_stopped=true "
                    "and their words to keep it going, or stop to end it.")
        # An icon with no name, clicked by its id, says nothing of what it is: a trash can would not ask first.
        # Said in words, it is found by sight and its words count (FastExecutor.by_sight).
        if self.fast and (icon := next((line for line in lines if (m := re.fullmatch(r"\s*(?:click|double) #(\d+)\s*", line))
                                        and re.search(rf"^#{m[1]} [^\"\n]*$", self.listed, re.M)), None)):
            return (f"Not run: {icon.strip()} is an icon with no name. Click it by what it looks like instead, for example "
                    'click "the scissors icon".')
        if self.fast and self.fast.busy:  # the model's newest step replaces the executor's goal
            self.log("do_replaced_by_act")
            self.fast.stop()
        await self._end_wait()
        self.acting = True
        try:
            out = await self.send(lines, "model")
            if out["status"] == "error" and self.fast:
                out = await self.fast.by_sight(lines, out, lambda again, ts: self.send(again, "model", frame_ts=ts))
        finally:
            self.acting = False
        self.result = (time.time(), out["status"])
        result = f"{out['status']}: " + "; ".join(out["results"])
        if self.held_at:
            return result + ". Then " + TAKEN_OVER
        if out["status"] == "needs_ok":
            return self.ask_user()
        if out["status"] == "held":
            return (f"Cut off while the user was talking ({'; '.join(out['results'])}); nothing is wrong. Check the "
                    "new screen and go on with the request.")
        # The model sometimes took a step's result as the end of the request (opened the site,
        # never searched).
        return result + (". Check the new screen and do the next step until the request is done."
                         if out["status"] == "ok" else "") + await self.on_screen()

    async def do(self, goal: str, until_stopped: bool, context: str = "", max_steps: int | None = None) -> str:
        self.last_act_at = time.time()
        if self.paused:
            return "The user said stop. Do nothing until they ask for something new."
        if self.held_at:
            return TAKEN_OVER
        if self.instant_confirmed and time.time() - self.instant[1] < 3:  # do("scroll down") scrolled 3 more times (T3)
            return "Already done automatically."
        if p := self.pending:
            # Gemini resent the held step with do while the user answered: its new hold dropped their yes (verify5).
            if not p["heard"]:
                return self.ask_user()
            while self.pending is p and p["heard"]:
                await asyncio.sleep(0.05)
            if p.get("ran"):
                return "It ran on the user's yes by itself; you will be told the result. Do not call act or do for it."
        if until_stopped and self.words_goal_at and self.fast.busy:
            # Already running in the user's own words; Gemini's once read "Click the Go button, then click
            # the Next checkbox every time it appears" off the screen (T7s: 64% clicked).
            self.words_goal_at = 0.0
            self.log("do_kept", goal=goal)
            return DO_STARTED
        self.words_goal_at = 0.0
        self.log("do", goal=goal, until_stopped=until_stopped)
        # In the background, not blocking the tool call: blocked, Gemini stayed silent until the
        # executor was done (first words 6.3 s after the user, p50 of 6 runs, and none during T7)
        # instead of 2.2 s, and the tasks took as long either way (out/blk-b vs out/blk-nb).
        self.doing = asyncio.create_task(self._do_and_report(goal, until_stopped, context, max_steps))
        return DO_STARTED

    async def _do_and_report(self, goal: str, until_stopped: bool, context: str = "", max_steps: int | None = None) -> None:
        await self._end_wait()
        result = await self.fast.run(goal, max_steps=300 if until_stopped else max_steps, repeat=until_stopped, context=context)
        self.result = (time.time(), "ok" if result.startswith("done") else "stopped")
        self.log("do_result", goal=goal, result=result)
        if result.startswith(STUCK):
            self.stuck = (goal, result, time.time())
        if self.doing is not asyncio.current_task() or self.paused or self.held_at:
            return  # replaced by a newer goal, or the user said stop or took over: nobody waits for this result
        if result.startswith("needs") and self.pending:
            news = f"The executor did part of \"{goal}\" ({result.split('; done so far: ')[-1]}). " + self.ask_user()
        else:
            news = (f"The executor's result for \"{goal}\": {result}"
                    + ("; do it with act instead" if result.startswith("failed") else "")
                    + ". Go on with the user's request, or tell them in a few words that it is done." + await self.on_screen())
        self.session.generate_reply(instructions=news)

    def drop_pending(self, p: dict, **why) -> None:
        """Forgets the held step and takes its amber box off the screen: left there, it read as Sky still waiting (Roy, 12-21)."""
        self.pending = None
        self.declined[p["ask"]] = time.time()
        self.log("ok_dropped", ok_id=p["ok_id"], **why)
        asyncio.create_task(self.show([], ["held", "held_label"]))

    async def _answer(self, p: dict) -> None:
        """Once the user has said all of it: a plain yes runs the held-back step, a no drops it, and
        anything else (a question, "hold on", "later") gets the question once more."""
        while self.pending is p and not self.heard_all(MID_ASK_S if p.get("mid") else ANSWER_QUIET_S):
            if p["heard"] and not PLAIN_YES.match(grammar.normalize(p["heard"])):
                break  # no yes in their first words: the rest is a new request, not more answer (Roy, 12-21: 14 s held)
            await asyncio.sleep(0.05)
        if self.pending is not p:
            return  # a stop, or a new refusal
        said = p["heard"]
        heard = grammar.normalize(said)
        if "?" in said or not plain_yes(heard, p["ask"]):
            # Anything but a plain yes drops the held step and is a new request (Roy, 12-21: once held, Sky kept
            # asking the same question and would not do what he said next). Nothing held ever runs without a yes.
            self.drop_pending(p, heard=said)
            return
        self.pending, p["ran"] = None, True
        self.log("ok_yes", ok_id=p["ok_id"], lines=p["lines"], heard=p["heard"])
        out = await self.send(p["lines"], p["source"], frame_ts=p["frame_ts"], ok_id=p["ok_id"])
        result = f"{out['status']}: " + "; ".join(out["results"])
        if out["status"] == "ok":
            self.ok_done = (time.time(), p["lines"], result)
            news = (f"The user said yes, so this ran: {p['ask']} → {result}. Tell them in a few words, then go on "
                    "with their request if anything is left.")
        elif out["status"] == "needs_ok":
            # Refused before it ran, the user's mouse having moved after the question, say: told only the
            # result, Sky said "I'll go ahead and submit that" (verify4, 2 of 2). send() made it pending again.
            news = (f"The user said yes, but it did not run: {out['results'][0]}. Tell them plainly that it was not "
                    "done yet and why, then ask again. " + self.ask_user())
        else:
            news = f"The user said yes, but it did not run: {result}. Tell them in a few words that it was not done."
        self.session.generate_reply(instructions=news)

    async def _ask_again_if_quiet(self, p: dict, onset: float, said: str) -> None:
        # Told to say at most "Okay." to a yes, Gemini said just that to "Yes, thanks." and went quiet (verify5: 7 of 7).
        end = time.time() + 8
        while time.time() < end and not (self.state == "listening" and self.said[0] > onset
                                         and time.time() - self.state_at > 0.5):
            await asyncio.sleep(0.1)
        asked = self.said[0] > onset and re.search(r"\?|\bshould i\b", self.said[1], re.I)
        if (self.pending is p and not p["heard"] and self.speech_onset == onset and self.last_act_at < onset
                and self.state == "listening" and not asked):
            p["asked"] = 0.0
            self.log("ok_ask_again", ok_id=p["ok_id"], said=self.said[1])
            self.session.generate_reply(instructions=(
                f"The user's answer \"{said}\" was no plain yes, so nothing ran. In one short sentence, tell them it is "
                f"not done yet and ask: \"Should I {p['ask']}?\""))

    def on_state(self, state: str) -> None:
        self.state, self.state_at = state, time.time()
        if state == "speaking":
            self.speaking_at = self.state_at
            if self.pending and not self.pending["asked"]:
                self.pending["asked"] = self.state_at  # the first thing Gemini says after the refusal: its question
                self.pending["mid"] = self.talking or self.state_at - self.quiet_at < MID_ASK_S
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
        if SPEAK:
            stalled = self.last_act_at < start and ANNOUNCES.search(text.strip())
        else:
            # Silent, it can end its turn after a step without a word.
            start, stalled = at, self.speech_onset < self.last_act_at < at
        if self.state_at == at and self._may_nudge(start) and stalled:
            self._nudge("announced a step and ended its turn" if SPEAK else "ended its turn after a step")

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

    async def stop(self, why: str, interrupt: bool = True) -> None:
        self.paused, self.stopped_at = True, time.time()
        self.pending, self.waiting = None, False  # the stop ends the computer's hold too
        self.hearing = self.words_goal_at = 0.0
        self.log("stop", why=why)
        if self.fast:
            self.fast.stop()
        try:
            await self.ctx.room.local_participant.perform_rpc(
                destination_identity=COMPUTER, method=RPC_STOP, payload=why, response_timeout=5
            )
        except Exception as e:
            self.log("stop_rpc_failed", error=str(e))
        if interrupt and self.session:
            try:
                self.session.interrupt()
            except RuntimeError:
                pass  # session not running yet or already closed

    async def stop_tool(self) -> str:
        if not self.paused:
            await self.stop("gemini stop", interrupt=False)
        return "Stopped: nothing runs on the screen until the user asks for something new. Tell them in a few words."

    async def on_transcript(self, text: str, final: bool, *, original: str | None = None) -> None:
        self.navigation = None
        if final:
            self.utterance = f"{self.utterance} {original or text}".strip()
        if not text:
            return
        action = grammar.match(text)
        if action == grammar.STOP:
            if not self.paused:  # stopping on an interim is safe, and every ms counts here
                self.log("instant", text=text, action="stop", final=final)
                await self.stop("spoken stop")
            return
        if self.hearing and time.time() < self.old_final_by:
            if final:  # the end of what they said before the hold
                self.old_final_by = 0.0
        elif self.hearing:
            if final:
                self.hold_heard = f"{self.hold_heard} {text}".strip()
            if self.telling and not grammar.lead_in(text) and not grammar.asks_to_wait(text):
                self.more_words = True
        if self.paused and self.speech_onset <= self.stopped_at:
            return  # a late transcript of words said before the stop must not undo it
        if final and grammar.normalize(text):
            self.paused = False
        if self.held_at and self.speech_onset > self.held_at and not self.held_mid and grammar.normalize(text):
            self.log("hold_released", text=text)
            self.held_at = 0.0
        if (self.fast and self.fast.busy and not self.fast.repeat and self.speech_onset > self.last_act_at
                and grammar.normalize(text)):
            # "No, wait, search for X instead": the old goal's next steps must not run meanwhile.
            self.fast.pause()
            if final:
                asyncio.create_task(self._resume_after(self.speech_onset, self.final_at))
        if self.words_goal_at and self.fast.busy:  # more words of the same request
            self.fast.retarget(" ".join(self.words + [text]))
            self.words_at = time.time()
            if final:
                self.words.append(text)
        elif self.fast and not self.paused and not self.held_at and grammar.repeating_click(text) \
                and self.speech_onset > self.last_act_at:
            # Gemini's do comes 1.1-2.0 s after the user's last word; targets came and went meanwhile,
            # and the executor's first look then clicked one just as it went (verify3: 3 of 7 T7 runs).
            self.words_goal_at = self.words_at = self.last_act_at = time.time()
            self.words = [text] if final else []
            self.log("do", goal=text, until_stopped=True, by="words")
            self.doing = asyncio.create_task(self._do_and_report(text, True))
        if final and self.pending and self.speech_onset > self.pending["at"]:
            p = self.pending
            if self.speech_onset > p["asked"] > 0:
                if not p["heard"]:
                    asyncio.create_task(self._answer(p))
                p["heard"] = (p["heard"] + " " + text).strip()
            else:
                self.drop_pending(p, heard=text)  # they spoke before being asked: that is no answer
        # A final can be just one fragment. History needs the whole turn, including words already routed.
        if action in (["back"], ["forward"]):
            self.instant_confirmed = False
            if final and not self.pending and grammar.match(self.utterance) == action:
                self.navigation = action
                asyncio.get_running_loop().call_soon(self._navigate)
            return
        # An interim that already ends a sentence ("Scroll down.") comes ~200 ms before the
        # final. If the final turns out longer, the extra scroll is harmless, and the model's
        # own action is not swallowed because instant_confirmed stays False.
        if action and (final or text.rstrip().endswith((".", "!", "?", "。"))):
            self._instant(action, text, final)
        if final:
            self.instant_confirmed = bool(action) and time.time() - self.instant[1] < 3

    def _navigate(self) -> None:
        if not self.navigation or self.talking or self.paused or self.held_at or self.pending:
            return
        if self.turn_detector and self.turn_end <= self.speech_onset:
            return
        if not self.turn_detector and (delay := self.quiet_at + HOLD_QUIET_S - time.time()) > 0:
            asyncio.get_running_loop().call_later(delay, self._navigate)
            return
        action, self.navigation = self.navigation, None
        self._instant(action, self.utterance, True)
        self.instant_confirmed = True

    def _instant(self, action: list[str], text: str, final: bool) -> None:
        if time.time() - self.instant[1] > 1.5:
            self.instant = ({_key(line) for line in action}, time.time())
            self.log("instant", text=text, action=action, final=final)
            asyncio.create_task(self._send_logged(action))

    async def _resume_after(self, onset: float, heard: float) -> None:
        await asyncio.sleep(RESUME_S)
        # The user said no more (counted from the first of "No. Wait. Search for ...", the old plan ran
        # on 4.5 s after the last), and Gemini kept the goal.
        if self.speech_onset == onset and self.final_at == heard and self.fast and not self.waiting:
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

        instructions = INSTRUCTIONS if SPEAK else INSTRUCTIONS.replace(INSTRUCTIONS.splitlines()[-1], SILENT)
        super().__init__(instructions=instructions + (DO_INSTRUCTIONS if ctrl.fast else ""),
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
    async def look(self) -> str:
        """List what is on the screen now to click or type into, one line each: #id, role, name (none for an
        icon) and its middle X,Y (0-1000). Call it when you need an id and have no list since the screen changed."""
        return await self.ctrl.elements() or "The computer lists nothing here: click by label, or by X Y."

    @function_tool
    async def stop(self) -> str:
        """Stop everything on the screen at once: the executor's steps, also a goal that repeats until
        stopped, and any command still running. Call it whenever the user wants the work to stop."""
        return await self.ctrl.stop_tool()

    @function_tool
    async def delegate(self, task: str) -> str:
        """Hand a writing or coding task (a script, a small program, a document) to Claude Code,
        which works on it in the background and reports back when done.

        Args:
            task: the user's request in their own words, with every detail they gave
        """
        return self.ctrl.hand_off(task)


def inference_stt(**kwargs):
    return inference.STT(
        model="deepgram/nova-3", language="en-US", sample_rate=16000,
        extra_kwargs={"interim_results": True, "endpointing": 100, "punctuate": True,
                      "smart_format": False, "filler_words": True}, **kwargs)


def finalize_inference_stt(stream):
    # Nova's public flush only drains audio. The SDK drains the tail before queued controls.
    from livekit.agents.inference.stt import _STTControl

    stream._input_ch.send_nowait(_STTControl({"type": "session.finalize"}))


async def _instant_stt(ctrl: Controller, track: rtc.Track) -> None:
    if ctrl.routes.stt:
        ctrl.log("inference_stt", model="deepgram/nova-3", mode="session.finalize")
        dg = inference_stt()
    else:
        dg = deepgram.STT(model="nova-3", language="en-US", interim_results=True, endpointing_ms=100)
    detector = await asyncio.to_thread(silero.VAD.load, min_silence_duration=VAD_SILENCE_S)
    eot = None
    if ctrl.turn_detector:
        try:
            eot = await asyncio.to_thread(TurnDetector)
        except Exception as e:  # without it the fast path waits for keys only; the agent must still hear
            ctrl.log("eot_failed", error=repr(e))
    stream, vad = dg.stream(), detector.stream()
    audio = rtc.AudioStream.from_track(track=track, sample_rate=16000, num_channels=1)

    # One Finalize per utterance: two in a row once lost "Scroll" from "Scroll down."
    finalized = loud = False

    def finalize():
        if ctrl.routes.stt:
            finalize_inference_stt(stream)
        else:
            stream.flush()
        ctrl.flushed_at = time.time()

    async def pump_audio() -> None:
        # Clean audio that stays quiet for 100 ms also ends the utterance: Silero takes another
        # ~150 ms to say so. Noisy audio never goes quiet here, and Silero still ends it.
        nonlocal finalized, loud
        quiet_since = None
        async for ev in audio:
            stream.push_frame(ev.frame)
            vad.push_frame(ev.frame)
            now = time.time()
            pcm = np.frombuffer(ev.frame.data, dtype=np.int16)
            heard = np.abs(pcm).max() > 1000
            if eot:
                eot.push(pcm, heard)
            if heard:
                quiet_since = None
                if not loud:
                    loud, finalized = True, False
                    ctrl.log("mic_loud")
                    ctrl.on_voice(True, now)
            elif loud:
                quiet_since = quiet_since or now
                if now - quiet_since >= 0.1:
                    loud = False
                    ctrl.log("mic_quiet", since=quiet_since)
                    ctrl.on_voice(False, quiet_since)
                    finalize()
                    finalized = True
                    if eot:
                        asyncio.create_task(turn_ended(quiet_since))

    async def turn_ended(at: float) -> None:
        for wait in (0.0, RECHECK_S):
            await asyncio.sleep(wait)
            if ctrl.mic is not track or ctrl.talking or ctrl.speech_onset > at:
                return
            ended, p, ms = await eot.check()
            if ctrl.mic is not track:
                return
            ctrl.on_turn(ended, p, ms, at)
            if ended:
                return

    async def finalize_on_silence() -> None:
        # Deepgram's own endpointing answers ~1 s after the user stops; a Finalize sent the
        # moment we hear silence gets the final transcript back in a few hundred ms.
        # On noisy audio the level never drops, so Silero tells when the user talks. On clean audio the
        # level does, and Silero's late word (the end of one sentence after the next began) is left out.
        async for ev in vad:
            if ev.type == vad_events.VADEventType.START_OF_SPEECH and loud:
                ctrl.on_voice(True, time.time() - ev.speech_duration)
            if ev.type == vad_events.VADEventType.END_OF_SPEECH:
                ctrl.log("vad_end", speech_s=round(ev.speech_duration, 2), finalized=finalized)
                if loud and time.time() - VAD_SILENCE_S > ctrl.speech_onset:
                    ctrl.on_voice(False, time.time() - VAD_SILENCE_S)
                if not finalized:
                    finalize()

    task = asyncio.create_task(pump_audio())
    vad_task = asyncio.create_task(finalize_on_silence())
    try:
        async for ev in stream:
            if ev.type in (stt.SpeechEventType.INTERIM_TRANSCRIPT, stt.SpeechEventType.FINAL_TRANSCRIPT):
                text = ev.alternatives[0].text if ev.alternatives else ""
                final = ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT
                if final:
                    ctrl.final_at = time.time()
                elif text:
                    ctrl.interim_at = time.time()
                if text:
                    ctrl.log("stt", text=text, final=final)
                    try:
                        await ctrl.on_transcript(text, final)
                    except Exception as e:  # one bad event must not end the instant route
                        ctrl.log("instant_error", error=str(e))
            elif ev.type == stt.SpeechEventType.END_OF_SPEECH:
                ctrl.log("stt_end_of_speech")
    except Exception as e:
        ctrl.log("stt_failed", route="inference" if ctrl.routes.stt else "direct", error=repr(e))
        raise
    finally:
        task.cancel()
        vad_task.cancel()
        await asyncio.gather(task, vad_task, return_exceptions=True)
        await asyncio.gather(audio.aclose(), vad.aclose(), stream.aclose())
        if ctrl.routes.stt:
            await dg.aclose()


async def entrypoint(ctx: JobContext) -> None:
    # Test rooms ("t-...") get their scripted voice from the computer client itself, and a
    # stand-in for Claude Code so tests never spend on it (each job has its own process).
    voice_from = COMPUTER if ctx.room.name.startswith("t-") else "user"
    if voice_from == COMPUTER:
        os.environ["SKY_CLAUDE"] = os.path.join(os.path.dirname(__file__), "..", "tests", "fake_claude.py")
    log = EventLog(os.path.join(os.environ.get("SKY_LOG_DIR", "out/agent"), f"{ctx.room.name}.jsonl"))
    await ctx.connect()
    pump = ScreenPump(log)
    if text_brain := os.environ.get("SKY_BRAIN") == "text":
        from .text_brain import TextController
        ctrl = TextController(ctx, log, pump)
    else:
        ctrl = Controller(ctx, log, pump)
    routes = ctrl.routes
    url = (server_url() or "") if routes.holo else ""
    if url or routes.executor:
        ctrl.fast = FastExecutor("" if routes.once else url, lambda lines, ts: ctrl.send(lines, "fast", frame_ts=ts), log,
                                 marks=ctrl.elements, inference_model=routes.executor, once=routes.once)
    fast = ctrl.fast
    if text_brain:
        from .text_brain import start
        # A mic can subscribe during executor warm-up. Deliver its words immediately.
        await start(ctrl, voice_from)

    def on_track(track: rtc.Track, pub: rtc.RemoteTrackPublication, p: rtc.RemoteParticipant) -> None:
        if p.identity == COMPUTER and pub.source == rtc.TrackSource.SOURCE_SCREENSHARE:
            ctrl.desktop = p.attributes.get("backend") == "desktop"
            if fast:
                fast.points = p.attributes.get("backend") == "desktop"
            asyncio.create_task(_read_screen(track, pump, ctrl))
        if p.identity == voice_from and pub.source == rtc.TrackSource.SOURCE_MICROPHONE:
            ctrl.listen(track)

    def on_unsubscribe(track, pub, p) -> None:
        if track is ctrl.mic:
            ctrl.listen(None)

    ctx.room.on("track_subscribed", on_track)
    ctx.room.on("track_unsubscribed", on_unsubscribe)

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
            await asyncio.wait_for(fast.warm(), 10 if routes.executor else 5)
            ctx.add_shutdown_callback(fast.close)
        except Exception as e:  # a stopped GPU leaves a dead URL behind; Gemini then acts alone
            log("fast_unreachable", url=url, model=routes.executor or "holo", error=repr(e))
            ctrl.fast = None
            if text_brain:
                ctrl.brain.model.set_executor(False)
            await fast.close()
            if routes.executor:
                raise
    if routes.once and url:
        try:
            await asyncio.wait_for(fast.attach_holo(url), 5)
        except Exception as e:
            log("fast_unreachable", url=url, model="holo", error=repr(e))
    if routes.holo:
        asyncio.create_task(_follow_gpu(ctrl, log, ctx))

    if text_brain:
        log("agent_ready", room=ctx.room.name, voice_from=voice_from, code=CODE, brain="text",
            routes=ctrl.routes.describe(ctrl.brain.model.names[0], bool(ctrl.fast and ctrl.fast.url)))
        return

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
        # Gemini 4 Live answers only in audio (TEXT alone: 1007): silent, it still speaks, but nobody hears it
        # and nothing waits for it to be played.
        room_options=room_io.RoomOptions(participant_identity=voice_from, video_input=False, audio_output=SPEAK,
                                        close_on_disconnect=False),  # a page reload must not end the session
    )
    session.input.video = pump
    log("agent_ready", room=ctx.room.name, voice_from=voice_from, code=CODE,
        routes=ctrl.routes.describe(os.getenv("SKY_MODEL", "gemini-4-live"), bool(ctrl.fast)))


async def _follow_gpu(ctrl, log, ctx) -> None:
    """The executor of a GPU that comes up after the session started, or comes back at a new URL: Roy's 05:00 session
    (12-21) began while the app's new GPU was still warming and kept a dead URL, so it ran with no executor at all."""
    while ctx.room.isconnected():
        await asyncio.sleep(5)
        url = server_url()
        if not url or (ctrl.fast and ctrl.fast.url == url.rstrip("/")):
            continue
        if ctrl.routes.once:
            try:
                await asyncio.wait_for(ctrl.fast.attach_holo(url), 5)
                log("fast_attached", url=url, repeat_only=True)
            except Exception as e:
                log("fast_unreachable", url=url, model="holo", error=repr(e))
            continue
        fast = FastExecutor(url, lambda lines, ts: ctrl.send(lines, "fast", frame_ts=ts), log, marks=ctrl.elements)
        try:
            await asyncio.wait_for(fast.warm(), 5)
        except Exception as e:
            log("fast_unreachable", url=url, error=repr(e))
            await fast.close()
            continue
        fast.points = getattr(ctrl, "desktop", False)
        old, ctrl.fast = ctrl.fast, fast
        ctx.add_shutdown_callback(fast.close)
        log("fast_attached", url=url, replaced=bool(old))
        if old:
            old.stop()
            await old.close()
        if (brain := getattr(ctrl, "brain", None)) and hasattr(brain, "model"):
            brain.model.set_executor(True)


async def _read_screen(track: rtc.Track, pump: ScreenPump, ctrl) -> None:
    async for ev in rtc.VideoStream(track):
        md = getattr(ev, "metadata", None)
        ts = md.user_timestamp / 1e6 if md is not None and md.user_timestamp else time.time()
        pump.offer(ev.frame, ts)
        if fast := ctrl.fast:  # the session's executor now: it may come up after the session started
            fast.offer(ev.frame, ts)


if __name__ == "__main__":
    # One local demo machine that other work keeps near 100% CPU: the server routes jobs by
    # (1 - load), and slow imports blew the 10 s process-init timeout, so rooms got no agent.
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, load_fnc=lambda *_: 0.0, load_threshold=float("inf"),
                              initialize_process_timeout=60, num_idle_processes=2,
                              port=0))  # a draining old worker keeps 8081 until its rooms end
