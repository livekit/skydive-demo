# #47 LiveKit Skydive demo: BRIEF

Written 2026-12-19 02:20 UTC (12-18 18:20 PST). Fixed after this.

## The claim

A working Skydive-style demo on LiveKit: you talk, an agent that watches the screen over LiveKit operates the computer, answers by voice, and stops the moment you take over. It runs today in browser mode (an isolated Chromium window the agent drives), with measured latencies. Desktop mode (your real Mac) is coded and waits only on you granting two macOS permissions.

## Deliverables and how each is checked

1. One command starts everything (`./run.sh browser`): local LiveKit server, agent, computer client, voice web page. Check: `scripts/smoke.py` connects, sees the screen track and gets a tool round trip.
2. Scripted tasks in browser mode, driven by synthesized speech (macOS `say` → WAV published as the mic), checked on the page state, not on what the agent says:
   - T1 "open Wikipedia and search for WebRTC" → URL ends in `/wiki/WebRTC`.
   - T2 fill the local test form (name, email, track) and stop before submit → field values read back from the DOM, form not submitted.
   - T3 instant commands ("scroll down", "go back") → scroll position / URL changes with no model call.
   - T4 correction mid-task ("no, search for LiveKit instead") → final URL ends in `/wiki/LiveKit`, no action from the old plan after the correction.
   Pass bar: each task passes at least 2 of 3 runs.
3. Takeover and stop, checked in the action log: after a user input event or Esc×2/STOP, no agent action runs; a command decided on a frame older than the last user input is refused (nack). STOP → executor blocked p95 < 300 ms.
4. Latency table from the same runs, each number traceable to a log file: speech end → first action (instant route and model route, p50/p95), and per command capture→ready, ready→start, execution (the split Skydive's own `CommandTiming` uses).
5. A short recording of a browser-mode run plus its action log.
6. Desktop mode: capture, input injection, takeover detection and a permission self-check implemented. Check: the self-check prints the exact missing permissions on this Mac; a real run is listed under "Waiting on you".

## Pass bars (set before results)

| Metric | Bar |
| --- | --- |
| Task success, each of T1–T4 | ≥ 2/3 runs |
| Instant command, speech end → action | p50 < 500 ms |
| Model route, speech end → first action | p50 < 2.0 s (Gemini Live, honest bar for route A) |
| STOP/Esc → executor blocked | p95 < 300 ms |
| Actions after takeover or stop | 0 |

## Boundaries

- No PRs, no merges, nothing posted to Slack or anywhere outside this Mac.
- Never drive Roy's real desktop without the permissions he grants himself. No input injection outside the demo Chromium window in browser mode.
- Main checkouts untouched. Code lives in this folder's own git repo.
- Spend: Gemini API ≤ $20. No cloud GPUs (route B self-hosted measurement is out of scope for this run).
- Secrets only read from 1Password at runtime into env vars, never written to files.

## Deadline

8 hours: 2026-12-19 10:15 UTC (02:15 PST). At the deadline, stop new work and write REPORT.md.

## Where things are

- Plan and research: `/Users/roy/Desktop/livekit/research_notes/skydive/PLAN.md`
- Code: this folder (`/Users/roy/Desktop/livekit/skydive-demo`), Python 3.12 venv in `.venv`, livekit-agents 1.9.6, livekit rtc 1.2.1.
- LiveKit server: local `livekit-server --dev` (1.14.1), ws://localhost:7880, devkey/secret.
- Model: Gemini 4 Live (`gemini-4-live`) with the inference team's Gemini key from 1Password (`staging environment / inference / gemini_api_key`).

## Assumptions

- (assumed) Browser mode is the primary demo, because this process has neither Screen Recording nor Accessibility permission (checked: both false).
- (assumed) Local LiveKit server, not a cloud project: no cost, no secrets in transit. Switching to cloud is a URL and key change.
- (assumed) Gemini 4 Live is the model (route A in PLAN.md). OpenAI Realtime is out because our plugin sends it no video.
- (assumed) Test commands are English, spoken by macOS `say`.
- (assumed) Voice for Roy's live use comes from a small web page (browser mic), so the Python client needs no microphone permission.

## Addendum (2026-12-19 04:25 UTC)

Roy extended the budget to 24 hours (taken as 24 hours from now): new deadline **2026-12-20 04:25 UTC (12-19 20:25 PST)**. The scope grew with the grill decisions recorded in STATE.md (Decision 0b): next week's internal demo on the real Mac, plus the 200 ms screen change → action target (worst 300 ms) via a self-hosted fast executor. Modal GPU budget for the whole run: ≤ $150.
