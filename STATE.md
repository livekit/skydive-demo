# #47 LiveKit Skydive demo: running
Now: setting up; writing agent and computer client (browser mode)
Next for you: nothing

## Plan
- [x] Workspace, BRIEF, local LiveKit server, venv (lead)
- [ ] Protocol between agent and computer client (lead)
- [ ] Computer client, browser backend: screen track, RPC executor, takeover, timings (lead)
- [ ] Agent: Gemini Live + video sampler + tools + instant grammar + stale-frame guard (lead)
- [ ] Desktop backend: capture, CGEvent injection, event tap, permission self-check (worker)
- [ ] Voice web page + run.sh (lead)
- [ ] Test harness: say → WAV → mic track, T1–T4, takeover tests, latency table (lead)
- [ ] Verifier pass, fixes, re-verify (verifier)
- [ ] Recording, REPORT.md, tracker (lead)

## Decisions
1. Browser mode first (Playwright Chromium), desktop mode second. This process has no Screen Recording or Accessibility permission, so only browser mode can be tested unattended. Switching: grant the two permissions, run `./run.sh desktop`.
2. Python computer client instead of a Swift app: same LiveKit protocol, hours faster to build and test. A Swift client is a later polish step.
3. Local `livekit-server --dev` instead of a LiveKit Cloud project. Switching costs a URL and key.
4. Gemini 4 Live as the model (route A). Self-hosted route B is out of scope for this run.

## Waiting on you
(none yet)

## Running jobs and resources
- Keep-awake held for this session.
- Playwright Chromium install (background, one-off).

## Results
(none yet)

## Surprises
- The X article Roy sent (2026-12-15, static analysis of Skydive 26.1213) independently confirms LiveKitWebRTC activity in Skydive's system logs, and adds details used in this design: commands carry `inputVideoCaptureNTPMilliseconds` so the client can refuse clicks decided on stale frames; `ModelVideoCadence` with `fpsCap` and `forceNextFrame`; `CommandTiming` split into capture→ready, ready→start, execution.
