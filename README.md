# Sky: a Skydive-style demo on LiveKit

You talk; an agent that watches the screen over LiveKit operates the computer, answers by voice, and stops the moment you touch the mouse or press Esc twice.

```
voice page (mic) ──┐                        ┌── Gemini 4 Live: hears you, sees frames, calls act()
                   ├── LiveKit room ── agent ┤
computer client ───┘  screen track ↑         └── Deepgram: "scroll down", "stop"… run without the model
  runs commands  ←── RPC computer.act (each command says which frame it was decided on)
```

## Run it

```bash
cd ~/Desktop/livekit/skydive-demo
./run.sh browser        # agent drives its own Chromium window
```

Open http://localhost:8765, press "Start talking", allow the mic, and say for example "open Wikipedia and search for WebRTC". The page shows what the agent sees. Move the mouse in the Chromium window or press Esc twice to take over.

`./run.sh desktop` drives your real Mac instead. It needs Screen Recording, Accessibility and Input Monitoring for the app you run it from; `python -m sky.desktop --check` prints exactly what is missing. Run it from Terminal so the grant survives Claude Code updates.

Keys come from 1Password at start (`env.sh`): the inference team's Gemini and Deepgram keys. The LiveKit server is a local `livekit-server --dev`.

## Check it

```bash
source .venv/bin/activate
pytest tests                       # unit tests, no keys
python -m tests.check_client       # client + browser over a real room, no model
python -m tests.run_task t1 t2 t3 t3b t4 t5 t6 --runs 3   # scripted voice tasks, needs the agent running
python -m tests.report out/runs    # task verdicts and latency table
```

## Files

- `sky/agent.py` the LiveKit agent: Gemini Live, screen pump, `act` tool, instant commands, stop.
- `sky/client.py` the computer: publishes the screen, runs commands, refuses stale ones.
- `sky/browser.py`, `sky/desktop.py` the two backends. `sky/protocol.py` the command lines.
- `web/` the voice page. `tests/` checks and scripted tasks.
- `BRIEF.md`, `STATE.md`, `JOURNAL.md`, `REPORT.md` the long-run record.
