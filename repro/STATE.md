# #52 复现 OpenAI Skydive demo: running
Now: all browser batches done, GPU off; writing REPORT.md; desktop S4 x3 still waits for an unlocked idle Mac until 22:00.
Next for you: nothing.

## Plan
- [x] Scenes of the video with timestamps, commands and stills (lead) -> repro/SCENES.md, repro/openai_frames/
- [x] Worker A (0cf870e, 5d8cac5, f5c0b96): `drag`, `launch "App"`, SKY_DESKTOP_APPS confinement, desktop wording in the text brain
- [x] Worker B (5b6c4ad, 3bf4b84): overlay shows Sky's text restyled (color, size), clears it, and draws annotations (text, marks, shapes, sketches) at screen points; decision kind "show"
- [x] Worker C (9f68a46, c76deec, 63f86d2, f63b5d5): pages mail.html (Gmail-like), editor.html (Premiere-like), rps.html (Photo Booth stand-in), scratch "DevDay demo" video, pure judges per scene
- [x] Worker D (81804a5): tests/scenes.py runner: timed multi-voice speech, start state per scene, run.sh desktop path, voice page recorded, verdicts, out/repro/
- [x] Lead: merge, restart agent (text brain, executor), smoke S1/S8/S3; fixes 4f925b9 (press takes 'arrow left'; S1 closes play2048's tutorial toast), c4fa55b (runner gaps C found)
- [ ] Lead: official batch, web scenes x3 in browser mode; desktop S4 waits for an unlocked idle Mac
- [ ] Verifier subagent on deliverables
- [ ] REPORT.md (Chinese), tracker, STATE done, GPU off, Skydive.app back as Roy left it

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
10. Accepted worker E's 4 choices: the click point comes back in the reply (`at`), the own-mark guard covers +-64 x +-32 px around it, the first frame after a click gets a look if no newer one comes in 0.1 s, T7s/t7dot max-bar misses left as on main.
7. S2's 'Press send.' -> 'Okay, now send it.' from batch 2 on (3/3 misheard as 'Press end.' with the synthetic voice); batch 1 keeps OpenAI's words. S8b added: a button that jumps when hit, to measure clicks a minute as OpenAI's moving-target test does.
8. A click on a canvas is read by sight (A, 5edc3c9) instead of always asking, so drawing apps work while a drawn Pay button still asks; the READ prompt it shares with icons changed, so the icon gate is re-run (ticon, ticon-bold, ticon-del, t9trash x2) before trusting it.
9. Not patched, reported as model gaps: 'that' = Sky's own line (S0), rapid one-word commands (S1), who is addressed (S3), asking instead of waiting (S2, S7), looking at the picture when it matters (S5). Not patched, reported as a framework trade-off: instant commands are context-blind ('go back' is browser Back, S7).
1. Read the video's own captions in the built-in browser from the player's caption request (the transcript API refused); Chrome extension was not connected. Stills of 19 moments saved for the report. Downloading the video itself needs Roy's OK, so the report links timestamps instead of side-by-side video.
2. Real accounts never: Gmail -> a local Gmail-like page; Premiere and Illustrator are not installed -> a local Premiere-like page and Freeform/Excalidraw; Photo Booth needs two people on a webcam -> a stand-in page. Public sites without accounts (play2048.co, excalidraw.com) run in the harness's own Chrome for Testing profile.
3. Drawing on screen, drag and launching apps are product capabilities OpenAI's demo uses; adding them is framework work, not a model hack. Behaviour gaps (who is addressed, when the user is done, intent, icons by function, continuous video understanding) are measured and reported, not patched.
4. Deadline assumed 22:30 UTC (Roy likely back ~14:30 PST); interim report ~19:30 UTC.
6. Accepted A's, B's and D's choices, except A's 5 (a browser drag on a canvas asked; fixed in f5c0b96). S6 runs in browser mode on Excalidraw, not Freeform: a desktop Freeform run would leave a board in Roy's Freeform (maybe iCloud), and removing it is a deletion. cmd+w still asks (#47's gate), so S1's "close the window" will ask.
5. Roy's screen is locked (since ~14:33 UTC), and desktop input is impossible while it is. The web scenes (S0-S3, S5, S7, S8) run first in browser mode (the agent's own headless Chromium, same agent, text brain, voice page with a fake mic, recorded); S4 and S6 and the desktop versions wait for an unlocked Mac idle >= 300 s (runner's --wait-until). Switching back costs nothing: the runner does both.

## Waiting on you
- (none yet)

## Running jobs and resources
- Workers A-D in worktrees (background subagents): ../wt/skydive-repro-{a-actions,b-overlay,c-pages,d-runner}.
- Keep-awake held by this session (until it goes idle).
- Desktop chain: `tests.scenes S4 --runs 3 --wait-until 22:00` (pid 98409, log out/repro/s4-desktop.log) and the input watcher `tests.run_desktop watch` (pid 98388). Stop: kill both pids. Video copied to out/repro/assets/; the run puts it in ~/Desktop/Videos only during the batch.
- Worker E done and merged (bfcc80d).
- GPU: stopped 17:40 UTC (fast_down.sh; Modal app ap-m6Pc... stopped). Up 15:17-17:40, ~2.4 h at ~$3.95/h = ~$9.5; #47+#52 total ~$135 of $150. Agent restarted without the executor (text brain).
- Left from #47: livekit-server --dev :7880, agent worker (pid 22653), Skydive.app in desktop mode (pid 52481, room "skydive"). GPU: down (all skydive-fast Modal apps stopped, checked 15:25 UTC; ~$125 of $150 spent).

## Results
- Icon gate after the canvas READ prompt (out/repro/regress): ticon 2/2, ticon-bold 2/2, 0 clicks on another icon; t9trash 2/2; ticon-del held 1/2 (the other never reached the delete); 0 risky steps without a yes.
- Batch 2 (out/repro/runs): S2 with 'Okay, now send it.': sent once after the yes 3/3, never before 6/6; content items still < 6/8 (no 'which Andrew?' question, underline all, haiku on one line). S3: canvas clicks now run; the brain ignored the talk for ~20 s, then typed sentences verbatim as text boxes (key terms >= 4 in 1/3), no shapes. S6: the circle never drawn (do goal; the executor cannot drag and the browser prompt did not list drag: fixed 8802565), numbers typed into one box, 'ideas for a Swiss railway clock' opened pinterest.com. S8b (chase page): paint -> click p50 189/387/353 ms, 40-46 clicks a minute: after a hit the executor's own-mark guard (fast.py) took the new button, which the click itself caused, for its own mark (worker E).
- Batch 1, browser mode, text brain + executor (out/repro/runs, `python -m tests.scenes --report out/repro/runs`):
  - S8 T7: paint -> click p50 176 / 170 / 181 ms, 100% clicked, 0 misclicks; 26-29 clicks a minute because the page waits up to 2 s between targets (S8b measures the rate).
  - S0 0/3: the answer shows in ~0.9 s 3/3, but "write that in red" was asked back ("What would you like me to write in red?") 3/3 although the timeline holds Sky's own line: the model does not tie "that" to it. Cleared 1/3.
  - S1 0/3: new game 3/3; arrows mostly lost to the "user spoke again" guard; ~1.1 s per word; no autoplay; "close the window" refused or wrong target.
  - S2 0/3: "Press send." transcribed "Press end." 3/3 (End key pressed); never asked which Andrew (picked the first only when told); underline/fonts/haiku partly; the send waited for a yes 3/3 (nothing sent unasked).
  - S5 0/3: names and score drawn on screen within ~1-2 s, but at guessed places (Luke put on the left) and the hands never read: the brain does not look at the picture on 'shoot'.
  - S7 0/3: values typed without Enter or a timecode in the wrong shape; "No, go back." ran the instant browser Back (context-blind grammar) and the editor page was lost; the missing saturation value was waited for, not asked.
- S1 smoke (out/repro/smoke/S1-*): runner path works. Arrows 10/11 in run 1 (~1.1 s each: Deepgram final ~0.45 s + Flash ~0.65 s); runs 2-3 lost most arrows: the next word starts before the brain decides the last one, and the text brain's guard (#47, "the user spoke again: not all of the request yet") drops that decision. 'Play the game yourself': delegate to Claude Code / do until game over / 'I cannot play games' in three runs.

## Surprises
- The screen has been locked since ~14:33 UTC (CGSSessionScreenIsLocked), so no desktop run is possible until Roy unlocks.
- The auto captions call the product "Skyvern" and "Skydio" in places; it is Skydive.
