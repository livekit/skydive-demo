# #47 LiveKit Skydive demo: waiting on you
Now: everything that needs no model key is built and checked; desktop backend worker still running; the model route waits on 1Password
Next for you: approve the 1Password prompt on screen (the op CLI reading the Gemini and Deepgram keys)

## Plan
- [x] Workspace, BRIEF, local LiveKit server, venv (lead)
- [x] Protocol between agent and computer client (lead)
- [x] Computer client, browser backend: screen track, RPC executor, takeover, timings (lead) — tests/check_client.py passes
- [~] Agent: Gemini Live + video sampler + tools + instant grammar + stale-frame guard (lead) — written, not yet run (needs keys)
- [x] Desktop backend: capture, CGEvent injection, event tap, permission self-check (worker) — 86 pure tests pass; live run needs your permissions
- [x] Voice web page + run.sh (lead) — page joins the room and shows the computer's screen; mic untested (blocked in the built-in browser)
- [ ] Test harness: say → WAV → mic track, T1–T4, takeover tests, latency table (lead)
- [~] Verifier pass, fixes, re-verify (verifier) — pass 1 done: 19 findings, all fixed or recorded (see Decisions 7–10); model-free check now covers takeover mid-command; re-verify after model runs
- [ ] Recording, REPORT.md, tracker (lead)

## Decisions
1. Browser mode first (Playwright Chromium), desktop mode second. This process has no Screen Recording or Accessibility permission, so only browser mode can be tested unattended. Switching: grant the two permissions, run `./run.sh desktop`.
2. Python computer client instead of a Swift app: same LiveKit protocol, hours faster to build and test. A Swift client is a later polish step.
3. Local `livekit-server --dev` instead of a LiveKit Cloud project. Switching costs a URL and key.
4. Gemini 4 Live as the model (route A). Self-hosted route B is out of scope for this run.
5. Click coordinates from the model are 0-1000 normalized (Gemini's native convention), mapped to frame pixels by the client. Switching to pixel coordinates is a one-line change in client.py.
7. A model command counts as decided on the newest frame the model had for at least 0.5 s before the tool call (SKY_REACTION_S). Stricter than receive time; more nacks right after you take over, which is the point.
8. Instant commands fire on final transcripts only (Deepgram endpointing 100 ms), so "scroll down to the comments" goes to the model. Costs about 100–300 ms on instant latency.
9. Gemini tools set to BLOCKING: one act at a time. Switching back to NON_BLOCKING lets the model talk while acting but allows overlapping acts.
10. T4 uses "Raspberry Pi" instead of BRIEF's "LiveKit": Wikipedia may have no LiveKit article. T1 also counts a direct `open en.wikipedia.org/wiki/WebRTC` as a pass. The smoke check for deliverable 1 is tests/check_client.py plus the agent-join wait in run_task.
11. Known limit: in the headed browser, clicks on Chromium's own address bar or tabs are invisible to takeover detection; a `wait N` line runs to the end before the next line is refused.
6. Desktop-mode worker's choices (16, listed in its report) accepted as is; notable: label clicks set AXManualAccessibility on the frontmost app (Chrome turns on its accessibility tree), scroll counts as user input, and the agent's cursor is drawn into frames.

## Waiting on you
- Desktop mode (optional, for driving your real Mac): open Terminal (not the Claude app, whose grant is tied to a versioned Claude Code path), grant Terminal both System Settings > Privacy & Security > Screen & System Audio Recording and > Accessibility, restart Terminal, then `cd ~/Desktop/livekit/skydive-demo && python -m sky.desktop --check` should say OK, then `./run.sh desktop`.
- 1Password approval for `op read 'op://staging environment/inference/gemini_api_key'` and `.../deepgram_api_key`. The first read at 02:23 UTC timed out; the second retry loop also got no approval. Now `scripts/await_keys_and_start_agent.sh` retries once a minute for up to 7 hours and starts the agent the moment you approve; the tests start right after.

## Running jobs and resources
- Keep-awake held for this session.
- Local livekit-server --dev on :7880 (pkill -f 'livekit-server --dev' to stop).
- scripts/await_keys_and_start_agent.sh: retries 1Password once a minute, then starts the agent worker (`pkill -f await_keys_and_start_agent; pkill -f sky.agent` to stop).
- Voice page server on :8765 (`pkill -f web.server`).

## Results
- Model-free client check, 16/16 true after fixes: fill by label, select option by name, stale command nacked, input or Esc in the middle of a command stops its remaining lines, the agent's own clicks/keys/scrolls never count as the user, Esc registered in 2 ms, scroll RPC round trip 28–51 ms → out/check/checks.json, `python -m tests.check_client`
- Unit tests 90/90 (grammar, parser, desktop pure logic) → `pytest tests`

## Surprises
- The X article Roy sent (2026-12-15, static analysis of Skydive 26.1213) independently confirms LiveKitWebRTC activity in Skydive's system logs, and adds details used in this design: commands carry `inputVideoCaptureNTPMilliseconds` so the client can refuse clicks decided on stale frames; `ModelVideoCadence` with `fpsCap` and `forceNextFrame`; `CommandTiming` split into capture→ready, ready→start, execution.
