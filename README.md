# Sky

Talk to your Mac and it does the work: open Gmail and write an email, find someone in Slack, play 2048.
Sky is a Skydive-style demo built on LiveKit. Your voice and your screen go into a LiveKit room, an agent
understands them, and the clicks and key presses come back to your Mac.

## How it works

```mermaid
flowchart TB
  subgraph mac["Your Mac"]
    mic["Microphone<br/>voice page"]
    screen["Screen<br/>~30 fps"]
    client["Computer client<br/>clicks, keys, safety check"]
  end
  room(["LiveKit room<br/>WebRTC: audio, video, commands (RPC)"])
  subgraph agent["Agent (LiveKit Agents)"]
    stt["Speech to text<br/>Deepgram"]
    router["Router<br/>simple commands, no model"]
    brain["Brain<br/>Gemini Flash: words + screenshot + element list"]
    holo["Executor<br/>Holo on a GPU, looks at every frame"]
  end
  mic --> room
  screen --> room
  room --> stt --> router --> brain --> holo
  router -. keys, stop .-> room
  brain -. clicks, typing .-> room
  holo -. one step per frame .-> room
  room --> client
```

A sentence goes through up to four steps. Deepgram turns your voice into text. The router runs simple commands
right away (arrow keys, stop). Anything else goes to the brain, which reads your words, a screenshot and the list
of buttons and fields, then clicks or types itself, or hands a step that must watch the screen to the executor.
Every command goes back through the room to the computer client on the Mac, which runs it.

| Part | What it does | Code |
|---|---|---|
| Router | Runs simple commands at once, no model | `sky/router.py` |
| Brain | Decides the next step from your words, a screenshot and the list of buttons and fields | `sky/text_brain.py` |
| Executor | Looks at each new frame and sends one click or key | `sky/fast.py` |
| Agent | Glues it together: audio, screen, tools, stop and hold | `sky/agent.py` |
| Computer client | Runs commands on the Mac, refuses risky or stale ones | `sky/client.py`, `sky/desktop.py`, `sky/browser.py` |

## How fast

| | Sky | OpenAI Skydive | Open-source clones |
|---|---|---|---|
| Screen change → click | 176 ms | 178 ms Fastest / 276 ms Default | OpenSkydive 112–150 ms per step |
| Simple command, speech end → action | 0.36 s | not published | Opensky 0.27 s, opendive 0.36 s |
| General request, speech end → first action | ≈1.0 s | not published | Freefall 1.23–1.68 s, Opensky 1.16–1.31 s |
| Moving target, clicks per minute | 171–183 | 210 Default / 322 Fastest | not published |
| Transport | WebRTC (LiveKit) | WebRTC | WebSocket or HTTP (almost all of ~20 read) |

Ours are our own measurements (12-20 and 12-21). OpenAI's come secondhand from its launch video; the clones'
are what their READMEs say. Of the 176 ms, LiveKit carries the frame in 33 ms; the rest is the model (110 ms)
and the click (30 ms). Nobody publishes accuracy; in a 12-minute live demo, 94% of Sky's 176 actions ran.
Sources and details: [`repro/COMPARE.md`](repro/COMPARE.md).

## Limits: no full-duplex model

OpenAI's Skydive model hears, watches and acts at the same time. Sky has no such model, so it chains separate
parts (speech to text, a text brain, a vision executor) and adds rules where one model would simply learn:

- **It waits for your words.** The brain decides on a transcript, so a general request starts about 1 s after you
  stop talking. It starts on partial words when it is safe, but it cannot act while you are mid-thought.
- **Talking and acting are taken turns, by rule.** While it works, your first word holds the screen until your
  words are in, then a rule decides: stop, carry on, or a new request. A full-duplex model would listen and act
  at once.
- **It only hears text.** Tone, hesitation and who you are talking to are lost; mishearings ("riding" for
  "writing") go straight into the request, and "not you, I'm talking to Sam" is a guess from words alone.
- **It sees snapshots, not video.** The brain looks at one screenshot per decision; only the executor watches
  frames, and it can only act, not reason about the whole task.
- **It does not talk back.** Sky answers with a short caption on the screen, not a voice.
- **Rules where a model would learn.** The router, the hold, dropping a turned-down step, the list of buttons:
  each fixes one failure we saw, and new apps will find new ones.

## Run it

The easy way is the menu bar app:

```bash
app/build.sh                 # builds app/build/Skydive.app
open app/build/Skydive.app   # then pick Start (Desktop) under the parachute icon
```

It starts the local LiveKit server, the agent, a GPU for the executor (about $5 an hour, off after 2 hours)
and the computer client, and opens the voice page. Stop ends everything it started.

From a terminal instead:

```bash
scripts/fast_up.sh                  # GPU for the executor; writes out/fast/url
SKY_BRAIN=text ./run.sh desktop     # or: ./run.sh browser, to drive its own Chromium window
```

Desktop mode needs Screen Recording, Accessibility and Input Monitoring; `python -m sky.desktop --check` says
what is missing. Keys come from the Keychain or 1Password (`env.sh`). Stop the GPU with `scripts/fast_down.sh`.

## Safety

- Nothing that sends, submits, pays or deletes runs without your spoken yes. Say anything else and it is dropped.
- Move the mouse, type, or press Esc twice and Sky stops touching the screen until you speak again.
- Say "stop" in any words and everything stops. Say "undo" and it presses ⌘Z.

## Tests

```bash
source .venv/bin/activate
pytest -q                                      # ~1,150 unit tests, no keys
python -m tests.scenes E1 E2 --mode browser    # live scenes: email, 2048 (needs the agent and GPU)
```

## More

- [`docs/DETAILS.md`](docs/DETAILS.md): every rule and option in full (the old README).
- [`REPORT.md`](REPORT.md), [`repro/`](repro/): how we reproduced OpenAI's launch demo and what we changed since.
