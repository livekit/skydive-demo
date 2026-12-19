# #47 LiveKit Skydive demo: running
Now: model-free parts built and checked; waiting for 1Password approval to start the Gemini agent
Next for you: approve the 1Password prompt on screen (the op CLI reading the Gemini and Deepgram keys)

## Plan
- [x] Workspace, BRIEF, local LiveKit server, venv (lead)
- [x] Protocol between agent and computer client (lead)
- [x] Computer client, browser backend: screen track, RPC executor, takeover, timings (lead) — tests/check_client.py passes
- [~] Agent: Gemini Live + video sampler + tools + instant grammar + stale-frame guard (lead) — written, not yet run (needs keys)
- [ ] Desktop backend: capture, CGEvent injection, event tap, permission self-check (worker)
- [x] Voice web page + run.sh (lead) — not yet opened in a browser
- [ ] Test harness: say → WAV → mic track, T1–T4, takeover tests, latency table (lead)
- [ ] Verifier pass, fixes, re-verify (verifier)
- [ ] Recording, REPORT.md, tracker (lead)

## Decisions
1. Browser mode first (Playwright Chromium), desktop mode second. This process has no Screen Recording or Accessibility permission, so only browser mode can be tested unattended. Switching: grant the two permissions, run `./run.sh desktop`.
2. Python computer client instead of a Swift app: same LiveKit protocol, hours faster to build and test. A Swift client is a later polish step.
3. Local `livekit-server --dev` instead of a LiveKit Cloud project. Switching costs a URL and key.
4. Gemini 4 Live as the model (route A). Self-hosted route B is out of scope for this run.

## Waiting on you
- 1Password approval for `op read 'op://staging environment/inference/gemini_api_key'` and `.../deepgram_api_key`. The first read at 02:23 UTC timed out; a retry loop (6 tries, 20 s apart) started 02:30 UTC. Without it the model route cannot run.

## Running jobs and resources
- Keep-awake held for this session.
- Local livekit-server --dev on :7880 (pkill -f 'livekit-server --dev' to stop).
- 1Password retry loop → starts the agent worker (`pkill -f sky.agent` to stop).

## Results
- Model-free client check: fill by label ok, stale command nacked, Esc registered in 2 ms, scroll RPC round trip 32–49 ms → out/check/checks.json, `python -m tests.check_client`
- Grammar/parser tests 4/4 → `pytest tests/test_grammar.py`

## Surprises
- The X article Roy sent (2026-12-15, static analysis of Skydive 26.1213) independently confirms LiveKitWebRTC activity in Skydive's system logs, and adds details used in this design: commands carry `inputVideoCaptureNTPMilliseconds` so the client can refuse clicks decided on stale frames; `ModelVideoCadence` with `fpsCap` and `forceNextFrame`; `CommandTiming` split into capture→ready, ready→start, execution.
