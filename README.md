# Sky: a Skydive-style demo on LiveKit

You talk; an agent that watches the screen over LiveKit operates the computer, answers by voice, and stops the moment you touch the mouse or press Esc twice.

```
voice page (mic) ──┐                        ┌── Gemini 4 Live: hears you, sees frames, calls act() or do()
                   ├── LiveKit room ── agent ┼── fast executor (do): a small vision model on a GPU, one step per new frame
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

Keys come from the Keychain (`sky-demo-gemini`, `sky-demo-deepgram`), else from 1Password (`env.sh`). The LiveKit server is a local `livekit-server --dev`. The agent worker keeps running between starts; after editing `sky/agent.py`, the next two rooms still run the old code (the worker keeps two processes warm).

Clicks and Enter decided by a model never submit, send, buy, pay, order, delete or confirm on their own. The computer judges what a click would actually hit and what has focus for Enter, Space and Delete, and answers anything that would submit, send, buy, pay or delete with an ok_id; only the same lines sent back with it after the user's spoken yes run, once, within 60 s. Sky asks the computer's question word for word, and the user's whole answer decides: a yes with no "no", "not", "wait" or "but" in it. Only agent participants may act or read the screen state; anyone may stop. `type` fails when no field has focus.

When you move the mouse or type in the window, Sky stops what it was doing on the screen and does nothing there until you speak again.

The page shows a latency panel once the computer runs commands: screen → action for each one, with the capture → ready, ready → start and execution split. To see the panel without running anything, open http://localhost:8765/?fake-timing=1.

### Fast executor (screen change → action in about 200 ms)

Gemini plans and talks; for on-screen steps it calls `do`, and a small vision model (Holo4-35B-A3B on a Modal GPU in Tokyo) looks at every new frame that changed and sends the next click or keystroke at once. Start it before the agent:

```bash
scripts/fast_up.sh                      # an H200; ~5-40 min to get one; writes out/fast/url
SKY_FAST_GPU=H100 scripts/fast_up.sh    # an H100 (as fast here, and found in ~8 min on 12-19)
MINUTES=60 scripts/fast_up.sh           # the GPU stops after this (default 120)
scripts/await_keys_and_start_agent.sh   # restart the agent so it picks up out/fast/url
scripts/fast_down.sh                    # stop the GPU now (about $5 an hour while up)
```

Without a reachable server the agent runs as before with `act` only, and Gemini is not offered `do`. The latency panel shows the executor's commands as `fast`. While the user talks over a one-off `do`, the executor holds its next command until Gemini has replaced the goal or 2.5 s after the user's last words. The Holo-3.1-4B (`SKY_FAST_MODEL=holo31-4b`) is not fit for repeating goals: on T7 it clicked empty screens 66-85 times per 30 buttons.

### Hand-offs to Claude Code

Ask for something to be written or built ("write me a Python script that renames my screenshots by date") and Sky hands it to Claude Code, keeps talking and acting while it works, and tells you when it is done. Claude Code runs headless in `out/delegate/<id>/` with only Read, Write and Edit, for at most 5 minutes (`sky/delegate.py`).

One-time setup, in Terminal: make a Claude Code token and keep it in the Keychain.

```bash
CLAUDE=$(ls -t "$HOME/Library/Application Support/Claude/claude-code/"*/*/claude.app/Contents/MacOS/claude | head -1)
"$CLAUDE" setup-token                                          # log in, copy the token it prints
security add-generic-password -U -a "$USER" -s sky-demo-claude -w   # paste the token
SKY_DELEGATE_REAL=1 pytest tests/test_delegate.py -s            # one real task to confirm
```

Test rooms (`t-*`) never call Claude Code: they get the stand-in `tests/fake_claude.py`.

## Check it

```bash
source .venv/bin/activate
pytest tests                       # unit tests, no keys
python -m tests.check_client       # client + browser over a real room, no model
python -m web.check_panel          # latency panel: one row per command that ran, no model
python -m tests.run_task t1 t2 t3 t3b t4 t5 t6 t7 t7s t8 --runs 3 --out out/runs   # scripted voice tasks
python -m tests.run_task t2y t2n --runs 3 --out out/confirm   # submit only on the user's spoken yes
python -m tests.bench_fast --task t7s --url $(cat out/fast/url)   # the executor alone, no Gemini
python -m tests.report out/runs    # task verdicts and latency table
python -m tests.demo_fast t7       # records T7 on the voice page (latency panel) into out/demo/fast
python -m tests.run_task dlg --runs 3 --out out/dlg   # hand-off to the stand-in Claude Code
python -m tests.live_path --room lp-1 --port 8797     # your path: run.sh, the voice page, a fake mic
```

Everything after `check_panel` needs the agent worker running and talks to Gemini. `run_task` speaks with macOS `say` through the computer's mic and judges the page, not the words. T5 (mouse move mid-task) passes only if no action starts after the takeover, T4 only if the correction lands while the old plan still runs (Wikipedia is slowed until then) and none of it runs after, T8 the same for a spoken "Stop.". T7 ("click the blue button every time it appears", `tests/pages/reaction.html`) and T7s (a 14 px link, a checkbox, a toast's Undo, `tests/pages/reaction_small.html`) need the fast executor: targets come and go on their own clock, each is timed from the page's own paint to the start of the click that hit it, and a run passes with p50 ≤ 200, p95 ≤ 300 and max ≤ 300 ms, ≥ 95% clicked and no misclick. `dlg` asks for a script, then for a Wikipedia search while the stand-in works (15 s), and passes when the script went to Claude Code, the search ran before it finished, and Sky spoke the result. `live_path` starts `./run.sh` three times on its own port and checks a task, STOP, Esc Esc, a reload, a denied mic and Ctrl-C; its report is in `out/live_path/<time>/report.json`.

## Files

- `sky/agent.py` the LiveKit agent: Gemini Live, screen pump, `act` and `delegate` tools, instant commands, stop.
- `sky/client.py` the computer: publishes the screen, runs commands, refuses stale ones.
- `sky/browser.py`, `sky/desktop.py` the two backends. `sky/protocol.py` the command lines.
- `sky/delegate.py` runs Claude Code in the background for the `delegate` tool.
- `web/` the voice page. `tests/` checks and scripted tasks.
- `BRIEF.md`, `STATE.md`, `JOURNAL.md`, `REPORT.md` the long-run record.
