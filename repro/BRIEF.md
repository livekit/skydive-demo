# #52 Reproduce OpenAI's Skydive launch demo on our LiveKit Skydive (fixed brief)

Roy, 12-20 06:30 PST: "去看 OpenAI 那个 demo，我希望你能够在我们这个场景下几乎复现 OpenAI 的 demo". He rests and reviews results, not steps.

## The claim Roy accepts or rejects
LiveKit's framework makes a Skydive-like product easy: on Roy's Mac (desktop mode, Skydive's text brain), most scenes of OpenAI's 12-14 launch livestream run the same way from the same spoken words, and the ones that don't fail for a reason a model trained for streaming computer use would close, not the framework.

## Deliverables
1. `repro/SCENES.md`: every scene of the video with timestamps, the spoken words, what Skydive did on screen, how fast (from the transcript and frames).
2. For each scene our closest equivalent on this Mac, run through Skydive (desktop mode, text brain) from scripted speech, measured and recorded.
3. `repro/REPORT.md` in Chinese: scene → ours → works / partly / no → numbers → recording, next to the video's timestamp; the gaps that need a model, plainly; decisions numbered.

## How each is checked
- A scene "works" when its pass bar (written in STATE.md before its first run) holds in >= 2 of 3 runs, judged from the page's own log or the app's state, not from what Sky says. "Partly" when some steps of the scene pass. Every number points to a run folder under `out/repro/`.
- Speed: speech end (last audible 10 ms of the spoken WAV) → first action, from the client log; screen change → click from the T7 page's own marks.
- Recording: the voice page (which shows the computer's screen track and Sky's text) recorded by the harness, plus stills of the matching OpenAI moments.
- A fresh verifier subagent re-reads the deliverables against these checks before done.

## Boundaries
- Never sign in, send, post, buy, pay, delete or change real data in Roy's accounts. Writing scenes use local test pages or scratch files the harness creates. Public sites only where no account is involved (play2048, excalidraw.com), in the harness's own Chrome for Testing profile.
- Desktop input only after Roy has been idle >= 300 s; any touch stops the batch. No other tool captures the whole screen during a live desktop run. No `op`, no keychain reads, no reading other processes' environments.
- Model-level gaps (knowing when the user is done, who is addressed, intent, icons by function, continuous video understanding) are reported, not patched with prompt hacks. New capabilities a product needs (drag, launching apps, drawing on screen) are framework work and fair to add.
- GPU (Modal H100 fast executor) total for #47+#52 stays <= $150 (~$125 spent at handover): about 6 h of H100 left. Always down when done.
- No pushes, PRs, Slack or messages to people. Code in git worktrees, merged into main when tested.

## Deadline (assumed)
12-20 22:30 UTC (14:30 PST), when Roy is likely back. Interim REPORT by ~19:30 UTC.

## Where things are
Repo /Users/roy/Desktop/livekit/skydive-demo (main), venv .venv, harness tests/run_desktop.py, live lock out/.live.lock (mkdir), GPU scripts/fast_up.sh / fast_down.sh, agent restart scripts/await_keys_and_start_agent.sh (SKY_BRAIN=text). Video https://www.youtube.com/watch?v=suIHOhNhgao.
