# #52 复现 OpenAI Skydive demo: running
Now: scenes extracted (SCENES.md); workers A (drag, launch apps, multi-app confinement), B (drawing and styled text on screen), C (scene pages, judges, scratch video), D (scene runner + recording) building in worktrees.
Next for you: nothing.

## Plan
- [x] Scenes of the video with timestamps, commands and stills (lead) -> repro/SCENES.md, repro/openai_frames/
- [~] Worker A: `drag`, `launch "App"`, SKY_DESKTOP_APPS confinement, desktop wording in the text brain
- [~] Worker B: overlay shows Sky's text restyled (color, size), clears it, and draws annotations (text, marks, shapes, sketches) at screen points; decision kind "show"
- [~] Worker C: pages mail.html (Gmail-like), editor.html (Premiere-like), rps.html (Photo Booth stand-in), scratch "DevDay demo" video, pure judges per scene
- [~] Worker D: tests/scenes.py runner: timed multi-voice speech, start state per scene, run.sh desktop path, voice page recorded, verdicts, out/repro/
- [ ] Lead: merge, restart agent (text brain), GPU up, baseline + live runs per scene x3, fix what blocks a scene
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
1. Read the video's own captions in the built-in browser from the player's caption request (the transcript API refused); Chrome extension was not connected. Stills of 19 moments saved for the report. Downloading the video itself needs Roy's OK, so the report links timestamps instead of side-by-side video.
2. Real accounts never: Gmail -> a local Gmail-like page; Premiere and Illustrator are not installed -> a local Premiere-like page and Freeform/Excalidraw; Photo Booth needs two people on a webcam -> a stand-in page. Public sites without accounts (play2048.co, excalidraw.com) run in the harness's own Chrome for Testing profile.
3. Drawing on screen, drag and launching apps are product capabilities OpenAI's demo uses; adding them is framework work, not a model hack. Behaviour gaps (who is addressed, when the user is done, intent, icons by function, continuous video understanding) are measured and reported, not patched.
4. Deadline assumed 22:30 UTC (Roy likely back ~14:30 PST); interim report ~19:30 UTC.

## Waiting on you
- (none yet)

## Running jobs and resources
- Workers A-D in worktrees (background subagents).
- Left from #47: livekit-server --dev :7880, agent worker (pid 22653), Skydive.app in desktop mode (pid 52481, room "skydive"). GPU: down at handover (~$125 of $150 spent).

## Results
- (none yet)

## Surprises
- The auto captions call the product "Skyvern" and "Skydio" in places; it is Skydive.
