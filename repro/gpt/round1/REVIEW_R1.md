# Review of PROPOSAL.md (round 1) by Claude

Checked against the logs: S2 routed "Go to Gmail and draft a new email." to Holo at 0.969 and "Okay. Now send it."
at 0.941; skydive.jsonl:64504 "No. No. No. No." became `click #123` (Discard draft), held by the gate. The E2
delegate run is real (repro/e2-gpt run 1).

Approved, build in this order, one commit each with its test:
1. Operating vs building (1). Add the positive requirement to `delegate`; do not remove or reword other rules.
2. Objection-only turn as a stop (5). Only completed turns made solely of negative interjections, no pending
   question, recent work on the screen.
3. Earlier next-frame admission for repeat clicks (2). Keep every existing guard; prove the early frames hold the
   target with logged capture offsets before relying on it.
4. List-only Flash on interim snapshots (6). Finals, results and looks keep the screenshot; log which path each
   decision took so M5 can be split by reason.
5. Caption edits keep the current caption (3).
6. Router authority, part A only (4): a HOLO route runs only for a single on-screen step; a request with more than
   one action or that asks to write, send or create content goes to Flash. Make the test structural or from the
   router's own data, not a list keyed to scene sentences; show on the logged router decisions how many routes
   change. Part B (new direct navigation and #id paths) is deferred to round 2.

Stop building by 16:45 UTC. Then write ROUND1.md: per commit, what changed, tests, and what the live A/B should
check. Do not run live scenes or restart anything; I run them.
