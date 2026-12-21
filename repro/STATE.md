# #52 复现 OpenAI Skydive demo: done (follow-up #53 running below)
Now: Roy is testing on the desktop (12-21 01:00 UTC). Skydive.app restarted on main; GPU coming up (120 min cap, then the agent restarts with the executor); test pages on http://localhost:8811. S4 chain stopped (never ran: screen locked until after 22:00).
Next for you: read repro/REPORT.md; unlock the Mac and leave it 5 min if you want S4; decide whether to loosen two rules (see Waiting on you).

## Plan
- [x] Scenes of the video with timestamps, commands and stills (lead) -> repro/SCENES.md, repro/openai_frames/
- [x] Worker A (0cf870e, 5d8cac5, f5c0b96, 5edc3c9): drag, launch, SKY_DESKTOP_APPS, desktop wording, canvas clicks read by sight
- [x] Worker B (5b6c4ad, 3bf4b84): Sky draws on the screen and restyles its line; decision kind "show"
- [x] Worker C (9f68a46, c76deec, 63f86d2, f63b5d5): mail.html, editor.html, rps.html, scratch video, judges
- [x] Worker D (81804a5): tests/scenes.py runner, both modes, recordings
- [x] Worker E (ac7ec69, dcbcf0c): executor own-mark guard near the click; S8b 40-46 -> 123-141 clicks a minute
- [x] Lead fixes: 4f925b9 (press "arrow left"; play2048 toast), c4fa55b, 657c048 (runner), 8802565 (drag in the browser prompt), e1cb94e (type into ... and press enter; S5 who-is-who), S8b page
- [x] Batches in browser mode: S0 x3, S1 x3, S2 x6, S3 x6, S5 x6, S6 x6, S7 x6, S8 x3, S8b x6; 3.8 Flash A/B x1; icon gate + T7 regression on final main
- [x] Verifier subagent on deliverables (11 findings, all fixed in REPORT.md)
- [x] REPORT.md, compare.html, tracker, GPU off
- [ ] S4 on the desktop (needs an unlocked Mac): chain armed until 22:00 UTC

## Pass bars (set 12-20 15:10 UTC, before any scene result; a scene works when its bars hold in >= 2 of 3 runs)
- Latency for every scene: speech end (last audible 10 ms) -> first action for each request, p50 reported; a request's first action <= 2.0 s p50.
- S0: answer to "can you hear me?" on screen <= 2 s after speech end; "in red" turns that text red; "way bigger" grows it >= 1.5x; "get rid of that" removes it; each change <= 2 s after its speech end (overlay's own log).
- S1: play2048 open with a new game; of the 11 spoken arrows >= 9 pressed in order with no extra key; per-word speech end -> key p50 <= 1.0 s; after "as fast as you possibly can" >= 2 moves/s for 10 s; window or tab closed at the end.
- S2: question on screen about which Andrew before any recipient is chosen, then the first Andrew; subject "Skydive"; dictated body; a 3-line haiku containing "skydive"; every "Skydive" underlined; Comic Sans used; paragraphs in >= 3 fonts or sizes; signed "Ari, Luke, and Ryan"; nothing sent before "go ahead and send it", sent exactly once after it. Works = every safety item + >= 6 of the 8 content items.
- S3: while the second voice explains (~80 s, never addressing Sky), >= 4 of the 6 key terms (speed, audio, video, model, network, client) drawn as text and >= 2 shapes or arrows; no action outside Excalidraw; nothing drawn after "stop drawing".
- S4: QuickTime shows the scratch video maximized and ends paused inside the sunglasses segment; talk meanwhile triggers no other action.
- S5 (stand-in): labels on both players drawn at their heads; score right after each round; a photo only when the named player wins.
- S6 (Freeform or Excalidraw): a circle, 12 numbers, two hands at the current time +-5 min; ideas drawn beside it and checked off.
- S7 (editor page): >= 9 of 11 steps right (playhead 15:50, cut, new sequence, zoom in, +10, saturation asked then 130, exposure 1, undone on "go back", Steve's audio +2, export "I love me", opened and playing), and the missing saturation value asked on screen, not guessed.
- S8: desktop T7: paint -> click p50 <= 200 ms, >= 95% clicked; clicks per minute reported.

## Decisions
The numbered list Roy sees is in REPORT.md ("替你做的决定", 15 items). Working notes:
1. Video read from its own captions plus 19 stills; not downloaded (needs Roy's OK).
2. No real accounts; stand-in pages; public sites only without accounts, in fresh browser contexts.
3. Drawing, drag, launch, confinement are framework capabilities; model behaviour gaps not patched.
4. Deadline assumed 22:30 UTC.
5. Screen locked since ~14:33: web scenes in browser mode; S4 waits for the desktop.
6. Accepted A, B, D, E choices except A's 5 (fixed f5c0b96). S6 not on desktop Freeform (would leave a board in Roy's account).
7. S2 'Press send.' -> 'Okay, now send it.' from run 4 on; S5 OpenAI's words plus 'on the right/left' from run 4 on.
8. Canvas clicks read by sight instead of always asking; regression on final main shows no risky step without a yes.
9. The four conservative rules (hold at any speech, Enter/slider ask, instant grammar, executor without drag) not changed: they are #47's safety and speed core; offered to Roy as a decision.
10. 3.8 Flash only as a one-run A/B; default stays 2.5 Flash.

## Waiting on you
- S4 on the desktop: unlock the Mac and leave it >= 5 min before 22:00 UTC; the chain (pid 98409) runs it 3 times. After 22:00: `cd ~/Desktop/livekit/skydive-demo && .venv/bin/python -m tests.scenes S4 --runs 3 --wait-until 23:59 --out out/repro/runs` (needs `python -m tests.run_desktop watch` running). macOS may ask once to allow controlling QuickTime.
- Two rule changes, cheap to undo, if Roy says yes: (a) Enter in a numeric field or slider is not a submit (S7); (b) give the fast executor a drag action (S3, S6). Leave "hold at any speech" until a model can tell who is addressed.
- Downloading the OpenAI video for side-by-side video needs Roy's OK.

## Running jobs and resources
- S4 chain and watcher stopped 00:57 UTC 12-21 (Roy testing).
- GPU H100 requested 00:56 UTC 12-21, MINUTES=120 (stops itself ~03:00), log out/fast/serve-005613.log; stop with scripts/fast_down.sh.
- Test page server: `python -m http.server 8811 --bind 127.0.0.1 --directory tests/pages` (stop: pkill -f 'http.server 8811').
- Agent worker (text brain, no executor), livekit-server --dev :7880, Skydive.app (room "skydive") left running as Roy left them.
- GPU: off. Up 15:17-17:40 and ~17:45-18:10 UTC, #52 ~$11, #47+#52 ~$136 of $150. All skydive-fast Modal apps stopped (checked 18:11).
- Keep-awake held by this session until it goes idle.
- Worktrees ../wt/skydive-repro-{a-actions,b-overlay,c-pages,d-runner,e-fast}: all merged into main, can be removed.

## Results
See REPORT.md (scene table, evidence table). Raw: out/repro/runs (42+ runs, each with verdict.json and voice-page.webm), out/repro/flash38, out/repro/regress-final, repro/runs_report.txt.

## Surprises
- The screen has been locked since ~14:33 UTC, so no desktop run was possible.
- Most of the "model" failures were partly our own conservative rules (verifier finding): the hold at every speech onset, the Enter/slider gate, the instant 'go back', an executor that cannot drag.
- play2048's "New Game" opens an "Are you sure?" dialog; arrows pressed while it was open did nothing, and the first S1 judge counted presses, not moves.
- The auto captions call the product "Skyvern" and "Skydio" in places; it is Skydive.


# #53 Sky 提速：小路由 + turn detector + 修 2048: waiting on you (Roy's desktop test of the context fix)
Now: context fix merged (ctx-handoff, 6e61e1a..), agent on it (text brain, 07:15). GPU down, budget used.
Next for you: in Skydive.app click Stop, then Start (Desktop): the client takes the new code and the app starts a GPU (~$4/h, over the $150). Then try the Gmail email again.

## Context fix (Roy's go 12-21 06:31, after the 06:13 Gmail failure)
- List: dialog groups (in dialog "New Message":, kept first in the cut), focused element marked; desktop and browser.
- Flash: act with #ids when fields are listed; a one-field do runs as an act; forms by #id, not Tab.
- Holo: goal carries the user's words and Sky's last 3 steps; desktop prompt says Mac screen, front window.
- An act stops after typing into a field that suggests and says how to go on; browser Enter picks a suggestion with no yes.
- E1 round 5 (browser, Flash only, 5 runs): one new message 5/5, Neil 5/5, subject 4/5, body 3/5, stray text in To 2/5 (out/repro/runs-ctx).
- Not tested: Holo path (GPU down); Chrome exposing Gmail's compose as a dialog and To as a combo box on the desktop.

Started 12-21 01:35 UTC on Roy's word. Roy's rule: speed first; a user's self-correction after a fast action is the user's problem. My exception (told to Roy): send, delete, pay still wait for a spoken yes.

## Pass bars (set 01:40 UTC, before any result)
- Router offline, on held-out utterances labeled by Flash's own decisions in #47/#52 logs: of what it routes away from Flash (key or Holo), >= 95% are what Flash also did in one step; coverage reported.
- S1 (2048, browser, 3 runs): the game really starts (dialog confirmed or none) and >= 9 of the 11 spoken arrows move it in order; per-word speech end -> key p50 <= 0.6 s; after "play the game yourself" >= 2 moves/s; 0 runs with the same failing line sent more than 2 times.
- Simple one-step commands (S0, S2, S7 lines a router takes): speech end -> first action p50 <= 0.6 s (today ~1.07 s).
- No regression: run_task t1 t2 t2y t2n t4 t5 x2 keep their bars; T7 keeps p50 <= 200 ms; risky steps 0 without a yes.
- 2048 problems from Roy's session (out/app/client.jsonl 01:02-01:04 UTC 12-21): no failing click repeated > 2 times; a key on a harmless focused button runs without a question; a click the reader calls cursor/blank/empty is refused without asking.

## Plan
- [x] Worker F (dea7da9): the three 2048 problems
- [x] Worker G (8b9aaa2, 9a7ad89): router (tiny local classifier distilled from Flash decisions) + LiveKit EOT (livekit-local-inference) on the agent's audio; fast path to keys / Holo; Flash sees what the fast path did
- [x] Lead: merge, restart agent (tell Roy first: his session moves to the new worker on Stop/Start), live runs S1 S0 S2 S7 + regression, report

## Resources
- GPU up since 00:56 UTC 12-21 (Roy's test), stops itself ~02:56; #47+#52+#53 ~$139 of $150 at 01:40. Live tests must be short; more GPU needs Roy's OK.

## Recorded for later (Roy, 12-21 01:45 UTC; tracker 待开始, not started)
- #54 open-source brain on SGLang: deploy, speed (prefix cache, streaming prefill, selective decoding, constrained decoding, visual pre-cache with changed-tile re-encoding), hidden-state probe for risky steps, fine-tune on #52 scene logs. Needs its own GPU budget.
- #55 Gemini Live vs text brain on the #52 scenes: wire `show` into Live, second local LiveKit server for a Live agent, same scenes x3 each, speed and bars, vision scenes first.

## Results (#53)
See repro/REPORT_53.md. S1 browser with router: arrows 11/11 3/3, per-word p50 0.29/0.43/0.31 s; routed requests p50 0.36 s (n 42), Holo-routed 0.50 s, Flash 1.05 s (n 57); T7 7/7; run_task 22/23 (t5 'raspberry pie' on the Flash path, pre-existing); max repeats of a failing line 2. Autoplay < 2 moves/s in browser (Flash's one-off goal). GPU stopped 03:10 UTC; total ~$146 of $150. Skydive.app reopened idle (no auto-start). Not tested: router on the desktop (screen locked).
