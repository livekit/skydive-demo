"""The text brain (SKY_BRAIN=text): Deepgram's streaming transcripts and the newest screen frame go to a
Gemini Flash text model, which decides while the user is still talking. Sky has no voice: its lines go
to the page as text.

The Controller (sky/agent.py) keeps the computer safe as with Gemini Live: it holds the computer while
the user talks, runs the instant grammar and stops, judges the user's yes for held steps and handles a
takeover. This brain stands in for the Live session it talks to (generate_reply, interrupt).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass

from google import genai
from google.genai import errors, types
from livekit.agents import APIConnectOptions, APIStatusError, inference, llm
from livekit.agents.utils import images

from . import agent, grammar, marks, protocol, router, routes

# Roy (12-20) wants a Gemini Flash model only. SKY_TEXT_MODEL goes before these. Fastest first (tests/probe_brain.py,
# 12-20, one text-only decision): 2.5-flash 515 ms, 3.5-flash-lite 529 ms (thinking off by level, not budget),
# 3.1-flash-lite 670-1300 ms; 3.6 and 3.8 Flash 1-2 s and more, 3.8 thinking even with a budget of 0.
FLASH = ("gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash-lite")
# "look": the element list only, and a screenshot when the model asks for one or the computer lists nothing;
# "low": the list and a small screenshot; "full": the list and the full screenshot (the first live runs).
# Roy (12-21): understanding comes from the screen, not from rules that make the list hold more (Gmail's fields, Slack's
# rows, a field's text were each missing from it); a small screenshot cost ~0.25 s per decision (tests/probe_brain.py, 12-20).
IMAGE = os.environ.get("SKY_TEXT_IMAGE", "low")
DECLINED_S = 60.0  # a held step the user turned down is not asked about again for this long, unless they name it
DEBOUNCE_S = 0.3  # an interim transcript starts a decision at most this often
MAX_CALLS = 3  # model calls in flight; an interim waits for the next one beyond this
CONTINUES = 12  # decisions on results alone, with no new words, before the brain waits for the user
REPEAT_S = 15.0  # act lines that ran are not run again within this long; a do goal that runs is kept
# A breath inside a request whose first step already runs is no new utterance: a hold would cut that step off.
MID_REQUEST_S = 1.5
FIELDS = {"field", "textbox", "searchbox", "combobox"}  # clicking one only puts the cursor there
# Steps the computer would ask about: one the user did not ask for in their words is left out of the model's step
# (t2, 12-20: "Fill in this form" became "...and submit registration", and the computer asked about it).
RISKY = r"submit|send|buy|pay|order|purchase|checkout|book|post|delete|trash|donate|merge|register|sign up|confirm"
_RISKY = re.compile(rf"\b({RISKY})", re.I)
# A sentence asks for such a step unless it says "don't", "not now", "hold off", "later" or "myself" ("I'll submit it
# myself later"), but "don't forget to submit it" does (verify8).
_NEG = re.compile(r"\b(don'?t|do not|never|not|no|without|hold off|wait|later|myself)\b", re.I)
_KEEP = re.compile(r"\b(don'?t|do not) forget\b|\bremember to\b", re.I)
# A spoken email, in quotes or after "email": "ada at example dot com" (the page refused the words, and the submit on
# the user's yes then did nothing, verify8).
_SPOKEN = re.compile(r"\b([\w.+-]+) at ([\w-]+(?: dot [\w-]+)*) dot (com|org|net|edu|gov|io|co|ai|dev|app)\b", re.I)
TRANSCRIPTION = "lk.transcription"
NOTE_CHARS = 300  # a timeline entry's length: each one is read again by every decision
LIST_S = 0.25  # the element list's wait: a page still loading answers late, and the last list serves meanwhile
JPEG = images.EncodeOptions(format="JPEG", quality=80)
SMALL = images.EncodeOptions(format="JPEG", quality=70, resize_options=images.ResizeOptions(
    width=768, height=480, strategy="scale_aspect_fit"))

SYSTEM = """You decide what Sky does. Sky operates {computer}. You get the user's words as a live transcript, often while they still speak, a timeline, the list of what is on the screen and sometimes a screenshot. Sky has no voice: it acts, and it answers questions in a short line of text.

Answer with one JSON decision:
- "wait": nothing new to start: the request is not clear yet, what runs covers it, or it is done.
- "act" with "lines": commands run once, in order:
    click #12            best: element 12 of the list
    click "label"        a button, link or field by its text
    type "text"          into the focused field; type "text" into #3 clicks field 3 first. In a form, type into each field by its #id: a tab can take a suggestion instead of moving on
    press enter | press tab | press escape
    scroll down 2 | scroll up 1 #12   for a named pane use an element inside it
    open example.com     a website, in the current tab
    back | forward
{desktop}  Pick a dropdown option by clicking its text. An element listed with no name is an icon: click it by what it looks like, e.g. click "the scissors icon" (the computer finds it by sight), never by its number.
{do}- "look": you must see the screen to decide (an icon, a picture, a layout the list cannot tell): you get a screenshot.
- "stop": the user wants the work on the screen to stop, in any words.
- "say" with "text": a short line shown to the user: only a question they must answer, a short answer to their question, or a problem you cannot get past. Never narration, "okay" or "done". "style": {"color": "red", "size": 40} shows it in that color and size (points, 15 is normal); "style" without "text" restyles the line shown now.
- "show": draws on the screen over any app, and the screenshots show it. "items": {"type": "text", "text", "x", "y"} (starts at x,y), {"type": "check", "x", "y"}, {"type": "circle" or "rect", "box": [x0, y0, x1, y1]} (the circle fills the box), {"type": "arrow" or "line", "from": [x, y], "to": [x, y]}, {"type": "path", "points": [[x, y], ...]} (a freehand sketch); each may have "color", "size" (text and check, points), "width" and an "id" (the same id replaces it). "clear": ids to remove first, "caption" for your line, or "all". X and Y are 0-1000 across and down the screen, as in the list.
- "delegate" with "task": the user wants something written or built (a script, a program, a document): Claude Code does it. Pass their words with every detail, and add "text": "Claude Code is on it." When the timeline says Claude Code finished, say in one or two sentences what it made and that it is in Sky's delegate folder.
  Only delegate when the user asks for a deliverable. Speed or autonomy in operating the current interface does not imply a request to build a tool.
- "ignore": the words are not for Sky: the user talking to someone else ("Hey Sam, can you open the window?"), a podcast, video or another person in the background (stories, past tense, a host talking to listeners), thinking aloud, small talk.

While the user is still speaking: once the words are clearly a request to Sky and its first step cannot change with more words, start that step with act: for "Open Wikipedia and search for ..." open wikipedia.org; for a form, click its first field. Only open or click before they are done; everything else waits for the end. Never act early on a story or on words to someone else. When the rest changes the goal ("no, wait, search for X instead"), give the new step once they are done. Never start again what runs or ran: wait.

Rules:
- When editing your current caption's appearance, use "say" with "style" only, omitting "text" unless asked to replace the words. To remove it use {"kind":"show","clear":["caption"]}. Only the current caption in Now is visible, not past replies. A selection in an app belongs to the document, not the caption.
- A named website: open it and use its own search box. No search engine unless asked.
- Type only what the user said: never make up a name, an email or any other value. While some are missing, wait for them.
- Once the user finishes asking to change a field without giving the value needed, ask for that value with "say" before editing it. Never guess or try a value while waiting.
- For name autocomplete use act, never do. Type only the user's own search text into a recipient field and end the batch. Inspect the refreshed suggestions: click the sole matching name or address immediately, even if other names appear. Only if multiple options match the same spoken name, ask which before choosing. Resolve their answer against the options now shown. Never take an unrelated first result.
- Change only what the user asked for: never tick, fill or choose a field they did not mention.
- Submit a form only once the user has given what each of its fields needs; until then fill what they gave and wait.
- Write what was spoken as it is written: "ada at example dot com" is ada@example.com, "example dot com" is example.com.
- The transcript comes from speech recognition and may spell a name or a product as common words: use what the user most likely meant.
- "Scroll down/up", "go back/forward", "page down/up" and "stop" said alone run by themselves: wait.
- The computer holds any submit, send, buy, pay or delete step until the user says yes, and Sky asks them itself. Never ask permission yourself: include the step when they asked for it. Never act on their yes or no to that question; anything else they say is a new request: the held step is dropped, so do what they now ask.
- The list's first line, page "...", is the page's title: it says where the page is (for a calendar, the dates shown).
- A date, page or item several steps away: take the direct way (the site's date picker or search, or its address: Google Calendar's week of November 1, 2026 is calendar.google.com/calendar/r/week/2026/11/1), not one "previous" at a time.
- After a step: if the request is not done, give the next step; once the page line or the screen shows what was asked, wait.
- A question about what is on the screen ("what's on my schedule", "what should I reply", "what does it say"): get there if needed, then answer look; once you see the screen, say the answer in one or two short sentences with the facts they asked for. Never leave a question unanswered.
- The list cannot tell apart same-named buttons on different rows (a "Move to trash" on each email): name the row in a do ('Click "Move to trash" on the email from Mom'), or answer look.
- Say only what a result or the screen shows: never that something was deleted, sent or done unless it shows.
- The screenshot is the truth when the list disagrees or lacks something (a row, a field's text, which box is in front): the list is only for clicking by #id. Something the screenshot shows and the list lacks: click it by its words, or use do.
- After a step ran on the user's yes, check the screenshot: if it did not go through (an error, a field marked wrong, the form still unsent), say so in a few words.
- A popup the user did not ask about: a site asking to show notifications or use the location, camera or microphone (Chrome's "... wants to" with Block and Allow), a banner offering desktop notifications, or a cookie banner: close it first with its close (X), "No thanks", "Block" or "Reject", never "Allow", "Accept" or an "OK" that turns something on, then go on with the request. Leave every other popup to the user.
- After the user took over the mouse or said stop, wait until they ask for something new.
- Timeline notes were written for a voice assistant: follow these rules on what to write."""

DO = """- "do" with "goal": the fast executor does the steps, looking at every new frame. Use it when the steps must watch the screen: a page or window not open yet, something that moves or shows up (a list of suggestions), a repeat. When what to click and type into is on the list now, act with its #id instead, all the fields in one act: type "Neil" into #120, type "Hi" into #125. In a goal, name only labels the list shows, word for word, or on a page not open yet the ones you expect there: 'Open wikipedia.org, type "WebRTC" into "Search Wikipedia" and press enter'. Include a submit or send step only when the user asked for it in their words: filling in a form is not submitting it. For something that repeats until stopped (click X every time it appears) set "until_stopped": true with the user's own words. A new do replaces the running one. The executor clicks, types, scrolls and presses keys; it cannot drag.
  For ongoing interaction with visible feedback, use "do" with "until_stopped": true and the user's goal. Let the executor choose each move.
"""


BROWSER = "the user's computer, a browser"
DESKTOP = ("the user's Mac: any app on it, through what its front window shows (the list is the front window's "
           "elements), and it starts or switches to an app by its name, with no Spotlight or Dock needed")
# Drag works in both backends (sky/browser.py, sky/desktop.py); the browser prompt lacked it, so drawing in Excalidraw
# went to the executor, which cannot drag (S6, 12-20).
DRAG_LINES = """    double "Videos"      a double click: opens a file or folder
    drag 300 400 600 700  press at one point, move to another and let go (0-1000 across and down the screen): draws a box or a line, moves an item
    drag #12 600 700     element 12 to a point
"""
DESKTOP_LINES = DRAG_LINES + """    launch "QuickTime Player"  starts an app by its name or brings it to the front
    press cmd+z          undo; cmd+up / cmd+down: the cursor to the top / end of a text. On this Mac every shortcut is cmd, never ctrl
"""


def system(executor: bool, desktop: bool) -> str:
    return (SYSTEM.replace("{computer}", DESKTOP if desktop else BROWSER).replace("{desktop}", DESKTOP_LINES if desktop else DRAG_LINES)
            .replace("{do}", DO if executor else ""))


def prompt(timeline: list[str], status: str, heard: str, complete: bool, listed: str, image: bool) -> str:
    """What one decision reads besides the system prompt."""
    user = (f'The user, {"done speaking" if complete else "still speaking"}: "{heard}"' if heard
            else "The user says nothing new.")
    return "\n".join(["Timeline, oldest first:", *(timeline or ["- nothing yet"]), "", f"Now: {status}",
                      'On the screen (click #id; focused has the cursor; holds "..." is a field\'s text; a line in dialog "name": starts what is in that dialog):', listed or "(nothing listed: answer look to see the screen)", user]
                     + (["The screenshot:"] if image else []))


def early(lines: list[str], listed: str) -> list[str]:
    """The one line words still being spoken may start: an open, or a click that puts the cursor in a field of the
    list; for 'type "Ada" into #1' its click, the text waiting for the last words (3.1-flash-lite typed early, 12-20
    probe). Nothing after it: an id read before an open names nothing on the next page, and a button may submit
    ("Search" alone clicked Wikipedia's search button, tignore 12-20)."""
    fields = [k for m in re.finditer(r'^#(\d+) (\S+)(?: "([^"]*)")?', listed, re.M) if m[2] in FIELDS
              for k in (f"#{m[1]}", f'"{(m[3] or "").lower()}"')]
    line = lines[0].strip()
    if m := re.fullmatch(r'type\s+".*"\s+into\s+(.+)', line):
        line = f"click {m[1]}"
    verb, _, target = line.partition(" ")
    return [line] if verb == "open" or verb == "click" and fields.count(target.lower()) == 1 else []


def one_step(goal: str) -> list[str] | None:
    """A goal that is one click, or typing into one field, by a label or #id: act runs it with no executor round trips,
    and a name nothing bears fails with the labels there are instead of being guessed at (Roy's Gmail, 12-21:
    'Type "Neil" into "Recipients"' opened a second new message). Not with a press enter: suggestions may need a look."""
    if m := re.fullmatch(r'(type "[^"]*" into (?:"[^"]+"|#\d+)|click (?:"[^"]+"|#\d+))\.?', goal.strip(), re.I):
        return [m[1][0].lower() + m[1][1:]]


def asked_risky(words: str) -> bool:
    return any(_RISKY.search(s) and (_KEEP.search(s) or not _NEG.search(s)) for s in re.split(r"[.!?]+", words))


def written(text: str) -> str:
    email = lambda m: f"{m[1]}@{m[2].replace(' dot ', '.')}.{m[3]}".lower()  # noqa: E731
    text = re.sub(r'"[^"]*"', lambda q: _SPOKEN.sub(email, q[0]), text)
    return re.sub(r"(?i)(e-?mail\W+(?:address\W+)?)" + _SPOKEN.pattern, lambda m: m[1] + email(
        _SPOKEN.match(m[0][len(m[1]):])), text)


def unasked(d: dict, words: str, listed: str) -> dict | None:
    """The step without what the user did not ask for (a submit, send, buy, delete...), or None when nothing is left."""
    if asked_risky(words):
        return d
    if "goal" in d and d["goal"]:
        if not _RISKY.search(d["goal"]):
            return d
        kept = [c for c in re.split(r",?\s+(?:and|then)\s+|[,;]\s+|\.\s+", d["goal"]) if c and not _RISKY.search(c)]
        return {**d, "goal": ", ".join(kept) + ". Do not submit or send anything."} if kept else None
    names = {f"#{m[1]}": m[2] for m in re.finditer(r'^#(\d+) \S+ "([^"]*)"', listed, re.M)}
    kept = [line for line in d["lines"] if not (line.startswith("click") and _RISKY.search(
        names.get(line.split(" ", 1)[-1].strip(), line)))]
    return {**d, "lines": kept} if kept else None


def schema(executor: bool) -> dict:
    kinds = ["wait", "act", "do", "look", "stop", "say", "show", "delegate", "ignore"]
    point, number = {"type": "array", "items": {"type": "number"}}, {"type": "number"}
    return {"type": "object", "required": ["kind"], "properties": {
        "kind": {"type": "string", "enum": kinds if executor else [k for k in kinds if k != "do"]},
        "lines": {"type": "array", "items": {"type": "string"}},
        "goal": {"type": "string"}, "until_stopped": {"type": "boolean"},
        "text": {"type": "string"}, "task": {"type": "string"},
        "style": {"type": "object", "properties": {"color": {"type": "string"}, "size": number}},
        "items": {"type": "array", "items": {"type": "object", "required": ["type"], "properties": {
            "type": {"type": "string", "enum": list(marks.SHAPES)}, "id": {"type": "string"}, "text": {"type": "string"},
            "x": number, "y": number, "box": point, "from": point, "to": point, "points": {"type": "array", "items": point},
            "color": {"type": "string"}, "size": number, "width": number}}},
        "clear": {"type": "array", "items": {"type": "string"}}}}


def _rank(name: str) -> tuple:
    version = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return -float(version[1]) if version else 0.0, "lite" not in name, "preview" in name


class Flash:
    """The decision model: one Gemini Flash call, text and maybe a screenshot in, JSON out. Another model would go
    behind __call__."""

    def __init__(self, log, executor: bool, desktop=lambda: False) -> None:
        self.client = genai.Client(http_options=types.HttpOptions(timeout=10_000, api_version="v1beta"))  # v1 refuses a system instruction
        self.log = log
        self.names = list(dict.fromkeys(filter(None, (os.environ.get("SKY_TEXT_MODEL"), *FLASH))))
        self.served: list[str] | None = None
        self.refused: set[str] = set()  # names that answered not found
        # Thinking off, then the JSON schema dropped: 2.5 Flash turns thinking off with a budget of 0, later ones may
        # want a level, and 3.5-flash-lite answered 400 "Request contains an invalid argument" to the first (12-20).
        self.configs = [(think, shape) for shape in ("schema", "json") for think in (
            types.ThinkingConfig(thinking_budget=0), types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL), None)]
        self.config_of: dict[str, tuple] = {}  # the settings each model took; a later 400 is that call's, not theirs
        self.desktop = desktop  # whether the computer is the Mac's desktop, which it says once it joins
        self.set_executor(executor)

    def set_executor(self, on: bool) -> None:
        """The prompt and schema with or without `do`: the executor may come up after the session started."""
        self.systems = {d: system(on, d) for d in (False, True)}
        self.schema = schema(on)

    def config(self, think, shape: str) -> types.GenerateContentConfig:
        return types.GenerateContentConfig(
            system_instruction=self.systems[self.desktop()], temperature=0.2, max_output_tokens=1024, response_mime_type="application/json",
            response_json_schema=self.schema if shape == "schema" else None, thinking_config=think,
            media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW if IMAGE == "low" else None)

    async def __call__(self, prompt: str, jpeg: bytes | None = None) -> dict:
        parts = [types.Part.from_text(text=prompt)]
        if jpeg:
            parts.append(types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"))
        while True:
            name = self.names[0]
            known = self.config_of.get(name)
            for config in [known] if known else self.configs:
                try:
                    r = await self.client.aio.models.generate_content(
                        model=name, contents=[types.Content(role="user", parts=parts)], config=self.config(*config))
                except errors.ClientError as e:
                    if e.code == 404:
                        await self._next_model(name)
                        break
                    if e.code != 400 or known:
                        raise
                    refused = e
                    self.log("text_model_config", model=name, refused=str(config), error=str(e)[:200])
                    continue
                self.config_of[name] = config
                d = json.loads(r.text)
                u = r.usage_metadata
                d["usage"] = u and [u.prompt_token_count, u.thoughts_token_count or 0, u.candidates_token_count]
                return d
            else:  # every setting refused (a TTS model, verify8): the next model, not a dead Sky
                if self.names[0] == name:
                    if len(self.names) == 1:
                        raise refused
                    self.log("text_model_refused", model=name)
                    self.names.pop(0)

    async def _next_model(self, missing: str) -> None:
        if self.served is None:
            self.served = [m.name.removeprefix("models/") async for m in await self.client.aio.models.list()
                           if "generateContent" in (m.supported_actions or [])]
            self.log("text_model_list", missing=missing, served=self.served)
        if self.names[0] != missing:
            return  # a call in parallel moved on already
        self.refused.add(missing)
        self.names = [n for n in self.names[1:] if n in self.served and n not in self.refused] or sorted(
            (n for n in self.served if "flash" in n and n not in self.refused
             and not re.search(r"live|tts|image|audio", n)), key=_rank)
        if not self.names:
            raise RuntimeError(f"no Gemini Flash model served besides {missing}")

    async def warm(self) -> None:
        """Finds a served model and opens the connection before the user's first words."""
        t0 = time.time()
        try:
            d = await self(prompt([], "nothing runs on the screen.", "", True, "#1 link \"Home\" 50,50", False))
            self.log("text_model_ready", model=self.names[0], ms=round(1000 * (time.time() - t0)), decision=d)
        except Exception as e:
            self.log("text_model_failed", model=self.names[0], error=repr(e))


def _decision(raw: str, schema: dict) -> dict:
    d = json.loads(raw)
    if not isinstance(d, dict) or d.get("kind") not in schema["properties"]["kind"]["enum"]:
        raise ValueError("invalid decision kind")
    kind = d["kind"]
    if any(not isinstance(d.get(k, ""), str) for k in ("text", "goal", "task")):
        raise ValueError("invalid decision text")
    if kind == "act":
        lines = d.get("lines")
        if not isinstance(lines, list) or not lines or not all(isinstance(s, str) and s.strip() for s in lines) or d.get("goal"):
            raise ValueError("invalid act lines")
        for line in protocol.expand(lines):
            protocol.parse_line(line)
    elif kind == "do":
        if len(d.get("goal", "").split()) < 2 or not isinstance(d.get("until_stopped", False), bool) or d.get("lines"):
            raise ValueError("invalid executor goal")
    elif kind == "delegate" and not d.get("task", "").strip():
        raise ValueError("missing task")
    elif kind == "say":
        style = d.get("style", {})
        if not isinstance(style, dict) or not (marks.style(style) or d.get("text", "").strip()):
            raise ValueError("invalid caption")
    elif kind == "show":
        items, clear = d.get("items", []), d.get("clear", [])
        if not isinstance(items, list) or not isinstance(clear, list) or not (items or clear) or not all(
                isinstance(k, str) and k for k in clear):
            raise ValueError("invalid drawing")
        for item in items:
            marks.item(item, "")
    return d


class InferenceFlash(Flash):
    """Same prompts and warm-up as Flash, with a single deadline across gateway capability probes."""

    def __init__(self, log, executor: bool, desktop=lambda: False) -> None:
        self.log, self.desktop = log, desktop
        preferred = os.getenv("SKY_TEXT_MODEL", "").removeprefix("google/")
        names = dict.fromkeys((preferred, *FLASH))
        self.names = ["google/" + n for n in names if re.fullmatch(r"gemini-\d+(?:\.\d+)?-flash(?:-lite)?(?:-preview)?", n)
                      and n != "gemini-3.5-flash-lite"]
        self.clients = {}
        self.config_of = {}
        self.set_executor(executor)

    async def aclose(self) -> None:
        await asyncio.gather(*(client.aclose() for client in self.clients.values()))

    async def __call__(self, prompt: str, jpeg: bytes | None = None) -> dict:
        t0 = time.perf_counter()
        ctx = llm.ChatContext()
        ctx.add_message(role="system", content=self.systems[self.desktop()])
        parts: list[str | llm.ImageContent] = [prompt]
        if jpeg:
            parts.append(llm.ImageContent(image="data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
                                          inference_detail="low" if IMAGE == "low" else "auto"))
        ctx.add_message(role="user", content=parts)
        shape = self.schema
        async with asyncio.timeout(10):
            while True:
                name = self.names[0]
                known = self.config_of.get(name)
                lowest = "none" if name == "google/gemini-2.5-flash" else "minimal"
                configs = [(fmt, effort) for fmt in ("json_schema", "json_object") for effort in (lowest, None)]
                schema_rejected = False
                for fmt, effort in [known] if known else configs:
                    if not known and fmt == "json_object" and not schema_rejected:
                        break
                    response = {"type": fmt}
                    if fmt == "json_schema":
                        response["json_schema"] = {"name": "sky_decision", "schema": shape}
                    key = name, effort
                    if key not in self.clients:
                        self.clients[key] = inference.LLM(model=name, **({"reasoning": effort} if effort else {}))
                    chunks, usage, first = [], None, None
                    try:
                        tries = max(1, len(routes.keys()))
                        for attempt in range(tries):
                            used = routes.use_key(self.clients[key])
                            try:
                                async with self.clients[key].chat(
                                    chat_ctx=ctx, response_format=response,
                                    conn_options=APIConnectOptions(timeout=10, max_retry=0),
                                    extra_kwargs={"temperature": 0.2, "max_tokens": 1024},
                                ) as stream:
                                    async for chunk in stream:
                                        if chunk.delta and chunk.delta.content:
                                            if not chunks:
                                                first = round(1000 * (time.perf_counter() - t0))
                                            chunks.append(chunk.delta.content)
                                        if u := chunk.usage:
                                            usage = [u.prompt_tokens, u.reasoning_tokens or 0, u.completion_tokens]
                                break
                            except APIStatusError as e:
                                if e.status_code != 429 or chunks or attempt == tries - 1 or not routes.rotate(used, self.log):
                                    raise
                    except APIStatusError as e:
                        if chunks:
                            raise
                        refused = e
                        if e.status_code == 404:
                            break
                        if known or name in self.config_of or e.status_code not in (400, 422):
                            raise
                        reason = f"{e.message} {e.body}".lower()
                        if re.search(r"schema|response[_ ]format|json_object|structured output", reason):
                            schema_rejected = True
                        elif not re.search(r"reasoning|thinking", reason):
                            raise
                        self.log("text_model_config", model=name, refused=[fmt, effort], status=e.status_code)
                        continue
                    d = _decision("".join(chunks), shape)
                    d["usage"] = usage
                    self.config_of[name] = fmt, effort
                    self.log("text_model_inference", model=name, format=fmt, reasoning=effort, first_ms=first,
                             ms=round(1000 * (time.perf_counter() - t0)), usage=usage)
                    return d
                if self.names[0] == name:
                    if len(self.names) == 1:
                        raise refused
                    self.names.pop(0)
                    self.log("text_model_refused", model=name, status=refused.status_code, next_model=self.names[0])


@dataclass
class Snap:
    """What a decision was made on."""
    heard: str  # the user's words of the open turn
    upto: int  # finals heard so far, counted since the start
    complete: bool  # the user was not in the middle of speaking
    at: float
    frame_ts: float = 0.0
    listed: str = ""  # the element list the decision read
    seq: int = 0
    closed: int = 0  # finals closed before its turn: the same in every decision on one utterance's words


class TextController(agent.Controller):
    """The Controller with the text brain in place of the Live session."""
    brain: TextBrain | None = None
    decided_on = 0.0  # capture time of the frame the brain's act was decided on
    # Off unless SKY_EOT=1: with LiveKit's end-of-turn model on, transcripts got much worse (Roy, 12-21); keys still route.
    turn_detector = os.environ.get("SKY_EOT", "0") == "1"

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
        original = text
        if self.brain:
            self.brain._show_user(text, final)
            text = self.brain.unrouted(text, final)
        await super().on_transcript(text, final, original=original)
        if self.brain and text:
            await self.brain.heard(text, final)

    def _navigate(self) -> None:
        if not self.navigation:
            return
        if self.brain and grammar.match(self.brain._words()) != self.navigation:
            self.navigation = None
            return
        super()._navigate()
        if self.brain and self.instant_confirmed and not self.navigation:
            self.brain._close(self.brain._upto(), "the user (an instant command, run by itself)")

    def on_turn(self, ended: bool, p: float, ms: float, at: float) -> None:
        super().on_turn(ended, p, ms, at)
        if ended and self.brain:
            self.brain.turn_ended()


class TextBrain:
    def __init__(self, ctrl: TextController, model, voice_from: str) -> None:
        self.ctrl, self.model, self.voice_from, self.log = ctrl, model, voice_from, ctrl.log
        self.timeline: deque[tuple[float, str]] = deque(maxlen=12)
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
        self.ran: tuple[list[str], float, int] = ([], 0.0, -1)  # the last act lines that ran, when, and their turn
        self.early = False  # a step started from words of the open turn
        self.answering: dict | None = None
        self.segment = uuid.uuid4().hex[:12]
        self.jpeg = (0.0, b"")
        self.router = router.Router()
        self.routed = (0, 0.0)  # words of an interim the fast path ran, and until when their final may still come
        self.routed_seq = 0  # Flash's decisions on words up to this one are dropped: the fast path took the words
        self.told_stuck = 0.0  # when the goal Flash was told is stuck ended
        self.said_at = 0.0  # the user's last final transcript with words
        self.failed: tuple | None = None  # (lines, times in a row, last at, result) of the last act that failed

    # --- what the Controller calls on its session

    def generate_reply(self, instructions: str) -> None:
        self.note("note: " + instructions)
        c = self.ctrl
        if c.pending and not c.pending["asked"]:
            asyncio.create_task(self.ask(again=instructions.startswith("The user said yes, but it did not run")))
        else:  # a step run on the user's yes: whether the page took it shows only on the screen (verify8)
            self._start("note", look=instructions.startswith("The user said yes, so this ran"))

    def interrupt(self) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.applied = self.seq  # decisions in flight were about the time before the stop
        self.queued, self.ran = None, ([], 0.0, -1)
        if self.slot:
            self.slot.cancel()
        self._close(self._upto(), "the user, before the stop")
        self.interim = ""
        self.note("everything on the screen was stopped (the user said stop or pressed Esc twice)")

    # --- the user's words

    def unrouted(self, text: str, final: bool) -> str:
        """The words of a transcript the fast path has not run: one it ran on an interim comes again, and as a final."""
        n, until = self.routed
        if final:
            self.routed = (0, 0.0)
        return " ".join(text.split()[n:]) if n and time.time() < until else text

    async def heard(self, text: str, final: bool) -> None:
        c = self.ctrl
        if c.paused and (c.speech_onset <= c.stopped_at or not final):
            return  # the stop's own words, or new ones before their final lifts the stop
        if final:
            self.said_at = time.time()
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
        recent = max(c.last_act_at, c.pump.last_act)
        if (not p and not (c.said[0] > recent and c.said[1].endswith("?"))
                and (c.acting or c.fast and c.fast.busy or time.time() - recent < 5)
                and self._objection()):
            if final and not c.talking:
                self.interrupt()
                await c.stop("spoken objection", interrupt=False)
            return
        if grammar.match(self._words()):
            if final and not c.navigation:
                self._close(self._upto(), "the user (an instant command, run by itself)")
            return
        if self._route(final):
            return
        if final:
            self._start("final")
        elif self.timer is None:
            self.timer = asyncio.get_running_loop().call_later(max(0.0, self.next_at - time.time()), self._start, "interim")

    def _objection(self) -> bool:
        return set() < set(grammar.normalize(self._words()).split()) <= {"no", "nope", "nah"}

    def turn_ended(self) -> None:
        c = self.ctrl
        if not (c.paused or (p := c.pending) and c.speech_onset > p["asked"] > 0 or self._objection() or grammar.match(self._words())):
            self._route()

    def _route(self, final: bool = False) -> bool:
        """The fast path: words the router is sure of start at once, and Flash never decides them. A key runs on
        its words alone; anything else once the user is done and those words are in: by the end-of-turn model, or
        without it (SKY_EOT off) at Deepgram's final transcript."""
        c = self.ctrl
        words = self._words()
        if not words or self.early or self.interim and not self.interim.rstrip().endswith((".", "!", "?")):
            return False  # a sentence still being said, or one whose first step Flash started
        t0 = time.perf_counter()
        kind, p, sure = self.router(words)
        ended = not c.talking and (c.speech_onset < c.turn_end <= max(c.final_at, c.interim_at) if c.turn_detector
                                   else final)
        # "The first one." answers "Which Andrew?": the executor would get the words without the question.
        last = self.timeline[-1][1] if self.timeline else ""
        answer = last.startswith("you wrote:") and last.endswith('?"')
        run = sure and (kind == "KEY" or ended and not answer)
        if kind == "HOLO":
            run = run and c.fast is not None and not c.pending and router.single_step(words)
        self.log("router", heard=words, route=kind, p=round(p, 3), sure=sure, ended=ended, run=run,
                 ms=round(1000 * (time.perf_counter() - t0), 2))
        if not run:
            return False
        if self.interim:  # its final, when it comes, is no new words
            self.turn.append(self.interim)
            self.routed = (self.routed[0] + len(self.interim.split()), time.time() + agent.FINAL_WAIT_S)
            self.interim = ""
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.routed_seq = self.seq
        self._close(self._upto(), "not for Sky, ignored" if kind == "IGNORE" else "the user")
        asyncio.create_task(self._fast(kind, words))
        return True

    async def _fast(self, kind: str, words: str) -> None:
        c = self.ctrl
        try:
            if kind == "IGNORE":
                await self._resume(self.applied)
            elif kind == "STOP":
                self.queued = None
                self.note("you (the fast path, at once): stop")
                await c.stop_tool()
            elif kind == "KEY":
                c.decided_on = c.pump.latest_capture  # the user's own words, on the screen they see now
                lines = [f"press {router.key(words)}"]
                self.note(f"you (the fast path, at once): act {json.dumps(lines)} → {await c.act(lines)}")
            else:
                out = await c.do(words, False, self._context(""), max_steps=1)
                self.note(f'you (the fast path, at once): do "{words}"' + ("" if out == agent.DO_STARTED else f" → {out}"))
        except Exception as e:  # a computer gone for a moment: Flash must still hear of it
            self.log("brain_step_failed", error=repr(e))
            self.note(f'you (the fast path, at once): {kind.lower()} "{words}" → failed: {e!r}')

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
        elif not c.pending and agent.NO.search(grammar.normalize(self._words())) and len(self._words().split()) <= 4:
            self._close(self._upto(), "the user (their no to the question: dropped)")  # not asked again at once (verify8)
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

    def _start(self, why: str, look: bool = False) -> None:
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
        asyncio.create_task(self._decide(self.seq, why, look=look))

    async def _decide(self, seq: int, why: str, retry: bool = False, look: bool = False) -> None:
        c = self.ctrl
        if self.interim and c.interim_at > c.final_at and c.heard_all(agent.FINAL_WAIT_S):
            self.interim = ""  # Deepgram drops a final with no words in it ("Uh"): its interim never ends
        snap = Snap(self._words(), self._upto(), not self.interim and not c.talking, time.time())
        interim = why == "interim" and not snap.complete and bool(self.interim) and not look
        if interim or IMAGE == "look" and not look:
            jpeg, snap.frame_ts, listed = None, c.pump.latest_capture, await self._listed()
            if interim and not (listed and re.search(r"^#\d+ ", listed, re.M)):
                jpeg, snap.frame_ts = await self._frame()
        else:
            (jpeg, snap.frame_ts), listed = await asyncio.gather(self._frame(), self._listed())
        path = "image" if jpeg else "list" if listed else "no_image"
        if listed is None:
            listed = "" if interim else c.listed
            path = "timeout_" + path
        snap.listed, snap.seq, snap.closed = listed, seq, self.closed
        self.calls += 1
        t0 = time.time()
        try:
            d = await self.model(self._prompt(snap, listed, bool(jpeg)), jpeg)
            if d.get("kind") == "look" and not jpeg and seq == self.seq and snap.heard == self._words():
                jpeg, snap.frame_ts = await self._frame()
                if jpeg and seq == self.seq and snap.heard == self._words():
                    path = "list_then_image"
                    d = await self.model(self._prompt(snap, listed, True), jpeg)
        except Exception as e:
            d = None
            self.log("brain_error", seq=seq, why=why, error=repr(e))
        finally:
            self.calls -= 1
        if d is None:
            if why == "interim" or seq != self.seq:
                return  # newer words get their own decision
            if not retry and not isinstance(self.model, InferenceFlash):
                self.seq += 1
                await self._decide(self.seq, why, retry=True, look=look)
            elif snap.heard and snap.complete:
                self._close(snap.upto)
                await self.say("Sorry, that did not get through. Please say it again.")
            return
        self.log("brain_decision", seq=seq, why=why, ms=round(1000 * (time.time() - t0)), heard=snap.heard,
                 complete=snap.complete, frame_ts=snap.frame_ts, decision=d, path=path,
                 # The list a step's #ids came from: without it, Roy's Gmail failure (12-21) could not be traced.
                 **({"listed": snap.listed} if d.get("kind") in ("act", "do") else {}))
        if interim and (seq != self.seq or snap.heard != self._words()):
            return
        if seq <= self.applied or snap.heard and seq <= self.routed_seq:
            return  # a newer decision ran, or the fast path took these words
        self.applied, self.judged = seq, max(self.judged, snap.upto)
        await self._apply(seq, d, snap)

    async def _listed(self) -> str | None:
        try:
            return await asyncio.wait_for(self.ctrl.elements(), LIST_S)
        except TimeoutError:
            self.log("list_late")
            return None

    async def _frame(self) -> tuple[bytes | None, float]:
        pump = self.ctrl.pump
        frame, ts = pump.latest, pump.latest_capture
        if frame is None:
            return None, 0.0
        if self.jpeg[0] != ts:
            self.jpeg = (ts, await asyncio.to_thread(images.encode, frame, SMALL if IMAGE == "low" else JPEG))
        return self.jpeg[1], ts

    def _prompt(self, snap: Snap, listed: str, image: bool) -> str:
        now = time.time()
        past = [f"- {now - t:.0f} s ago, {what}" for t, what in self.timeline]
        line = self.ctrl.board.line
        status = self._status() + " Current caption: " + (json.dumps(line, ensure_ascii=False) if line else "none")
        return prompt(past, status, snap.heard, snap.complete, listed, image)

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
        step = kind == "do" and len((d.get("goal") or "").split()) > 1 or kind == "act" and any(map(str.strip, d.get("lines") or []))
        # The user spoke again since these words (a breath between sentences): they are not all of the request yet.
        # Decided as all of it, "Fill in this form." got made-up values and a submit (t2, t2y, 12-20).
        if not snap.complete or c.speech_onset > snap.at and (c.talking or max(c.final_at, c.interim_at) > snap.at):
            if kind == "act" and step and (lines := early(d["lines"], snap.listed)):
                self.early = True
                self._queue(kind, {**d, "lines": lines}, snap)
            return
        self._close(snap.upto, "not for Sky, ignored" if kind == "ignore" else "the user")
        if kind in ("wait", "ignore"):
            if snap.heard:
                await self._resume(seq)
        elif step:
            if (p := c.pending) and snap.heard and snap.at > p["at"]:
                # Words after the question are more of the request: the held step was decided before them (verify8
                # v8okay: "Okay." then the email and the track); the new plan reaches it again.
                c.drop_pending(p, heard=snap.heard, why="more of the request")
            if (kept := unasked(d, self._recent_words(snap.heard), snap.listed)) != d:
                self.log("brain_unasked", step=kind, decided=d, kept=kept)
            if kept and kind == "do" and not kept.get("until_stopped") and (lines := one_step(kept["goal"])):
                self.log("brain_do_as_act", goal=kept["goal"])
                kind, kept = "act", {"kind": "act", "lines": lines}
            if kept:
                self._queue(kind, {**kept, "goal": written(kept["goal"])} if kind == "do" else
                            {**kept, "lines": [written(line) for line in kept["lines"] if line.strip()]}, snap)
        elif kind == "stop":
            self.queued = None
            self.note("you: stop")
            await c.stop_tool()
        elif kind == "delegate":
            self.note(f'you: delegate "{d.get("task") or snap.heard}"')
            c.hand_off(d.get("task") or snap.heard)
            if text:
                await self.say(text)
        elif kind == "show":
            self.note(f"you: show → {await c.show(d.get('items') or [], d.get('clear') or [])}")
            if self.seq == seq and not self.queued:  # what to do next may need what was drawn (a check after a step)
                self._start("result")
        elif kind == "say" and (line := text or d.get("style") and c.board.line and c.board.line["text"]):
            await self.say(line, d.get("style"))
        if c.pending and not c.pending["asked"]:
            await self.ask()

    def _recent_words(self, heard: str) -> str:
        """What the user said for this request: the open turn and what they said in the last half minute."""
        now = time.time()
        return " ".join([what for t, what in self.timeline if what.startswith("the user") and now - t < 30] + [heard])

    def _context(self, heard: str) -> str:
        """What one screenshot cannot tell the executor: the user's words and the steps Sky just took (Roy's Gmail,
        12-21: sent to type into the new message Flash had just opened, it clicked Compose again)."""
        now = time.time()
        done = [what.removeprefix("you: ") for t, what in self.timeline if what.startswith("you: ") and now - t < 30][-3:]
        return f"Words heard: {self._recent_words(heard)}\n" + "".join(f"Sky just did: {what}\n" for what in done)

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
                await self._execute(kind, d, snap)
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

    async def _execute(self, kind: str, d: dict, snap: Snap) -> None:
        c = self.ctrl
        if kind == "do" and c.fast and c.fast.busy and c.fast.goal == d["goal"]:
            self.log("brain_repeat", step=kind, what=d["goal"])
            if not (c.waiting or c.paused or c.held_at):
                c.fast.resume()  # paused over words that turned out to change nothing
            return
        if (kind == "act" and self.ran[0] == d["lines"] and self.ran[2] == snap.closed  # a new utterance runs again (verify8)
                and self.ran[1] > max(time.time() - REPEAT_S, c.input_at)):
            self.log("brain_repeat", step=kind, what=d["lines"])
            return
        if kind == "do" and self._stuck_again(d["goal"]):
            return
        if kind == "act" and (f := self.failed) and f[0] == d["lines"] and f[1] >= 2 and self.said_at < f[2]:
            # Roy (12-21): the same refused click sent 12 times in 13 s while he repeated himself.
            self.log("brain_failed_repeat", lines=d["lines"])
            self.note(f"you: act {json.dumps(d['lines'])} → not sent again: it failed twice ({f[3]}). Do it another way "
                      "(a label, the newest list, open URL) or say in a few words what is in the way.")
            self.failed = (f[0], f[1] + 1, f[2], f[3])
            if f[1] == 2 and not self.queued and self.seq == snap.seq:  # one more decision on it, not one per repeat
                self._start("result")
            return
        self.step, c.decided_on = self._what(kind, d), snap.frame_ts
        if kind == "do":
            out = await c.do(d["goal"], bool(d.get("until_stopped")), self._context(snap.heard))
            self.note(f"you: do {self.step}" + ("" if out == agent.DO_STARTED else f" → {out}"))
        else:
            out = await c.act(d["lines"])
            self.note(f"you: act {self.step} → {out}")
            if out.startswith("ok"):
                self.ran = (d["lines"], time.time(), snap.closed)
                self.failed = None
            elif out.startswith(("error", "Not run:")):
                f = self.failed
                self.failed = (d["lines"], (f[1] + 1 if f and f[0] == d["lines"] else 1), time.time(), out[:200])
        if c.pending and not c.pending["asked"]:
            await self.ask()
        # A broken line ("Not run, bad") is not retried; "Not run: #3 is an icon with no name" says how to go on (verify8).
        elif kind == "act" and out.startswith(("ok", "error", "Cut off", "Not run:")):
            t = time.time()
            while c.pump.latest_capture <= t and time.time() - t < 1:  # the next decision sees what it did
                await asyncio.sleep(0.03)
            if not self.queued and self.seq == snap.seq:  # a newer decision takes the result into account itself
                self._start("result")

    def _stuck_again(self, goal: str) -> bool:
        """The goal the executor just ended stuck, with no word from the user since: it would end the same way. Roy's
        2048 (12-21): "Play the 2048 game autonomously until stopped" was sent again on its own stuck result."""
        c = self.ctrl
        was, result, at = c.stuck
        if " ".join(goal.lower().split()) != " ".join(was.lower().split()) or self.said_at > at:
            return False
        self.log("brain_stuck_repeat", goal=goal, result=result)
        self.note(f'you: do "{goal}" → not sent again: the executor just ended this same goal stuck ({result}). Do it '
                  "another way (act, or other steps), or tell the user in a few words what is in the way.")
        if self.told_stuck != at:  # one more decision on it, not one after each repeat
            self.told_stuck = at
            self._start("result")
        return True

    @staticmethod
    def _what(kind: str, d: dict) -> str:
        return f'"{d["goal"]}"' if kind == "do" else json.dumps(d["lines"])

    # --- what the user sees

    async def ask(self, again: bool = False) -> None:
        c = self.ctrl
        if not (p := c.pending):  # a stop may have dropped it since
            return
        if self._turned_down(p["ask"]):
            # Roy (12-21): he said no to "Send now", and the next four steps that landed on it each asked or said so again.
            c.drop_pending(p, why="turned down before")
            self.note(f'the computer held "{p["ask"]}" again, which the user just turned down: left out. Do not try it again '
                      "unless they ask for it; do what they ask now some other way.")
            return
        if _RISKY.search(p["ask"]) and not asked_risky(self._recent_words(self._words())):
            # The executor clicked Submit after "Don't submit it" (verify8): a step declined is refused, not asked about.
            c.pending = None
            c.declined[p["ask"]] = time.time()
            self.log("ok_unasked", ok_id=p["ok_id"], ask=p["ask"])
            self.note(f'the computer held "{p["ask"]}", which the user did not ask for: left out')
            # Never silently: Roy waited on a search whose Enter was held and dropped with nothing on the screen (12-21).
            await self.say(f"Not done: {p['ask']}. Tell me if you want it.")
            return
        await self.say(("It did not run yet. " if again else "") + f"Should I {p['ask']}?")

    def _turned_down(self, ask: str) -> bool:
        """Turned down or left out in the last DECLINED_S, and not named in the user's words since."""
        at = self.ctrl.declined.get(ask, 0.0)
        if time.time() - at > DECLINED_S:
            return False
        since = grammar.normalize(" ".join([w for t, w in self.timeline if t > at and w.startswith("the user")] + [self._words()]))
        m = re.search(r'"([^"]+)"', ask)
        named = set(grammar.normalize(m[1] if m else ask.partition(", which ")[2] or ask).split()) - {"the", "and", "now", "for", "you"}
        return not named & set(since.split())

    async def say(self, text: str, style: dict | None = None) -> None:
        """Sky's line on the page and the screen; a style ({"color", "size"}) restyles it on the screen."""
        c = self.ctrl
        attributes = {"lk.segment_id": uuid.uuid4().hex[:12], "lk.transcription_final": "true"}
        try:
            if style := style and marks.style(style):
                attributes["sky.style"] = json.dumps(style)
        except ValueError as e:
            self.note(f"style not used: {e}")
            style = None
        self.log("agent_state", state="speaking")
        c.on_state("speaking")  # marks the Controller's question as asked
        c.said = (c.speaking_at, text)
        self.log("say_assistant", text=text, **({"style": style} if style else {}))
        c.state, c.state_at = "listening", time.time()  # set, not on_state: the Live session's nudges stay off
        self.log("agent_state", state="listening")
        self.note(f'you wrote: "{text}"' + (f" in {json.dumps(style)}" if style else ""))
        try:
            await c.ctx.room.local_participant.send_text(text, topic=TRANSCRIPTION, attributes=attributes)
            c.board.say(text, style)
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
        """An entry in the timeline, without the element list an act result ends with: the prompt has the newest."""
        what = what.split("\nOn the screen now")[0]
        self.timeline.append((time.time(), what if len(what) <= NOTE_CHARS else what[:NOTE_CHARS] + "…"))


async def start(ctrl: TextController, voice_from: str) -> Flash:
    model_type = InferenceFlash if ctrl.routes.brain else Flash
    model = model_type(ctrl.log, executor=ctrl.fast is not None, desktop=lambda: ctrl.desktop)
    if ctrl.routes.brain:
        ctrl.ctx.add_shutdown_callback(model.aclose)
    ctrl.brain = ctrl.session = TextBrain(ctrl, model, voice_from)
    ctrl.log("brain", brain="text", model=model.names[0], code=os.path.getmtime(__file__))
    asyncio.create_task(model.warm())
    return model
