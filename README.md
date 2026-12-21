# Sky

Talk to your Mac and it does the work: open Gmail and write an email, find someone in Slack, play 2048.
Sky is a Skydive-style demo built on LiveKit. Your voice and your screen go into a LiveKit room, an agent
understands them, and the clicks and key presses come back to your Mac.

## How it works

```
 Your Mac                         LiveKit room (WebRTC)                 Agent (LiveKit Agents)
 ─────────                        ─────────────────────                 ──────────────────────
 microphone  ── audio ─────────►                         ─────────►     speech to text (Deepgram)
 screen      ── video ~30 fps ─►                         ─────────►        │
                                                                           ▼
 computer    ◄── commands (RPC) ──                       ◄─────────     router ── simple commands (arrows, stop)
 client                                                                    │
 (clicks, keys,                                                            ▼
  safety check)                                                          brain: Gemini Flash
                                                                         (your words + screenshot + element list)
                                                                           │ steps that need to watch the screen
                                                                           ▼
                                                                         executor: Holo on a GPU (looks at every frame)
```

| Part | What it does | Code |
|---|---|---|
| Router | Runs simple commands at once, no model | `sky/router.py` |
| Brain | Decides the next step from your words, a screenshot and the list of buttons and fields | `sky/text_brain.py` |
| Executor | Looks at each new frame and sends one click or key | `sky/fast.py` |
| Agent | Glues it together: audio, screen, tools, stop and hold | `sky/agent.py` |
| Computer client | Runs commands on the Mac, refuses risky or stale ones | `sky/client.py`, `sky/desktop.py`, `sky/browser.py` |

## How fast

| | Sky | OpenAI Skydive |
|---|---|---|
| Screen change → click | 176 ms | 178 ms (Fastest) / 276 ms (Default) |
| Simple command, speech end → action | 0.36 s | not published |
| General request, speech end → first action | ≈1.0 s | not published |
| Moving target, clicks per minute | 171–183 | 210 / 322 |

Sources and the open-source comparison: [`repro/COMPARE.md`](repro/COMPARE.md).

## Run it

The easy way is the menu bar app:

```bash
app/build.sh                 # builds app/build/Skydive.app
open app/build/Skydive.app   # then pick Start (Desktop) under the parachute icon
```

It starts the local LiveKit server, the agent, a GPU for the executor (about $4 an hour, off after 2 hours)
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
