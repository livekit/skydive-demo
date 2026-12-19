# Journal (append-only)

- 2026-12-19 02:13 UTC, lead: kickoff. Roy handed over the demo with an 8-hour budget. Keep-awake on. Workspace created, livekit-server 1.14.1 installed via brew, venv with livekit-agents 1.9.6 (gemini-4-live supported).
- 02:15, lead: permissions check: CGPreflightScreenCaptureAccess=false, AXIsProcessTrusted=false → browser mode first.
- 02:16, lead: read the X article Roy sent (FishWoWaterA, 12-15) in the built-in browser; key design inputs recorded in STATE Surprises.
- 02:20, lead: BRIEF written.
- 02:45, lead: browser backend + computer client + agent + harness written. 1Password read timed out (needs Roy's approval); retry loop running in background. Model-free check (tests/check_client.py) passes: fill by label, 0-1000 coords, missing-label error, stale command nacked, fresh runs, Esc registered in 2 ms, after-stop nacked, scroll RPC round trip 32-49 ms. Committed.
- 02:31, lead: 1Password retry loop ended without approval. Voice page checked in the built-in browser: joins the room, shows the computer's screen track (1280 wide, address bar drawn); mic blocked in the pane (expected) → page now reports it instead of throwing.
- 02:35, worker: desktop backend done (sky/desktop.py, 604 lines), 86 pure tests pass, self-check names the app that needs the grant. Committed bb82f0e.
- 02:57, verifier: 19 findings (takeover input dropped during commands was the worst). Lead fixed all but two recorded limits; model-free check extended to 16 checks, all true. Committed.
- 03:05, lead: Roy approved 1Password (17th try). Agent worker up. T1 passed on first live run (speech end → first action 1.12 s). Full suite T1–T6 ×3 started 03:06.
