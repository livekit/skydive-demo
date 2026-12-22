# #59 round 5 for GPT: one clean answer, end to end

Roy (the owner) wants you, not Claude, to design and run this, because earlier rounds mixed things up. Claude only
relays. Roy's goal in his words: "我们整个 Skydive 移到 inference gateway 能不能变快？如果不能，告诉我是为什么，以及我们部署
开源模型对这个事情有没有帮助？"

So answer three questions with one clean, checked experiment:
1. Moving Sky's whole model pipeline from direct provider calls onto LiveKit Inference (the gateway), with the same
   models, does the user wait less from end of speech to first action? By how much?
2. If not, why: which step gets slower or faster (speech-to-text finalize, brain decision, executor step), with numbers.
3. Does an open model help: the brain on the gateway's LiveKit-hosted open model (google/gemma-4-31b-it), and anything
   else open you can run cheaply. Speed and whether the task still gets done.

## What we already know (check it, don't trust it)

- Gateway `google/gemini-2.5-flash` and `-flash-lite` are answered by LiveKit's own Gemma 4 31B
  (deployment livekit/livekit_gemma_durian). Gateway `google/gemini-3.5-flash-lite` is real Google.
- Google's direct API answers `gemini-2.5-flash` with model_version `gemini-3.5-flash-lite`.
- So name the model explicitly in every arm, and log the served model of every call. Sky does not log it today.
- `InferenceFlash` in sky/text_brain.py filters out `gemini-3.5-flash-lite`, so Sky cannot use real Gemini on the gateway
  without a code change. Direct `Flash` has a settings ladder (3.5-flash-lite refused thinking_budget=0 on 12-20).
- The gateway seems to ignore image_url detail "low" for Gemini (+847 prompt tokens per screenshot), and 46% of requests
  carried +655 prompt tokens. Part of the "why", not proven.
- Round 4 (out/opt/inf-ab4) is invalid: a leftover worker put the gateway brain into 13/30 direct scenes. sky-opt/ab.sh is
  fixed now (stops every old worker except #54's, and stops all at the end). sky-opt/score.py prints, per arm, how many
  scenes' brain went through the gateway.
- Earlier material, for context only: sky-infer/REPORT.md, sky-infer/GPT_AUDIT.md (your own audit), sky-infer/JOURNAL.md,
  repro/inference/ in the repo.

## Design rules

- Compared arms use the same models, verified per call from logs. Any scene whose logs don't match its arm is dropped
  and the count reported. If more than a couple are dropped, find why and rerun.
- Arms interleaved in time, at least 3 runs each over the 10 browser scenes (tests.scenes, --mode browser). sky-opt/ab.sh
  does two arms. Extend it or run it twice, your call.
- One thing differs between the two "same model" arms: the route. The repeated executor steps run on Holo (our own Modal
  GPU, not on the gateway). Say plainly what can and cannot move to the gateway.
- Primary metric: end of user speech to first action, p50 and p90, on request lines. Also each step's time, task passes,
  and the share of requests that got any action. Say how big a difference has to be before you call it real.
- Write your pass bars into your notes before you look at results.

## Where things are

- Repo /Users/roy/Desktop/livekit/skydive-demo (main has SKY_INFERENCE routes; default direct). Make a new worktree for
  your code: `git -C /Users/roy/Desktop/livekit/skydive-demo worktree add -b inf-r6 /Users/roy/Desktop/livekit/wt/skydive-inf6 main`,
  then symlink .venv and anything else it needs from /Users/roy/Desktop/livekit/wt/skydive-inf4 (look at how inf4 is set up).
  Commit on inf-r6. No push, no PR, no merge into main.
- Switch: SKY_INFERENCE=0 | 1 | subset of brain,stt,executor (once = one-off executor steps only). SKY_TEXT_MODEL picks
  the brain model, SKY_INFERENCE_EXECUTOR_MODEL the gateway executor model (sky/routes.py).
- Holo GPU: from the repo, `MINUTES=240 SKY_FAST_GPU=H100 bash scripts/fast_up.sh` (writes out/fast/url; Japan can take
  ~20 min), `bash scripts/fast_down.sh` when done. Stop it even if you fail.
- A/B: `bash /Users/roy/Desktop/livekit/sky-opt/ab.sh <name> <dirA> <dirB> <runs>` with INF_A / INF_B env; it waits for
  the GPU, swaps workers, runs scenes, writes out/opt/<name>. Score: from the worktree, `python3 /Users/roy/Desktop/livekit/sky-opt/score.py out/opt/<name>/A out/opt/<name>/B`.
- Keys: `export SKY_BRAIN=text SKY_INFERENCE=stt && source ./env.sh` in a worktree loads direct and gateway keys. The
  project is on the LiveKit Beta plan now (6M tokens/min).
- Offline checks: /Users/roy/Desktop/livekit/sky-infer/who_serves.py, replay_gw35.py, diag.py; 270 saved brain inputs in
  /Users/roy/Desktop/livekit/sky-oss/cases-live (read-only).

## Boundaries

- Do not print, read or copy keys or secrets yourself. Do not message anyone. No push, PR or merge.
- Another session (#54) works from /Users/roy/Desktop/livekit/wt/skydive-oss with its own LiveKit server on :7980 and
  Modal app skydive-oss-brain. Don't touch them. It has agreed not to run browser scenes while sky-opt/ab.sh runs.
- Kill only workers you started. Leave nothing running: no GPU, no worker, no background job.
- Long jobs: start them with nohup and a log, then check every few minutes with sleep. Your shell calls time out.
- Time: aim to finish within ~4 hours. If something blocks, narrow the scope and say so.

## Output

1. Notes as you go: /Users/roy/Desktop/livekit/sky-infer/R5_NOTES.md (design, pass bars before results, what you ran).
2. Final: /Users/roy/Desktop/livekit/sky-infer/R5_REPORT.md in simple Chinese for Roy. First the answer to his three
   questions in at most 5 short sentences. Then one table of the key numbers with the file behind each. Then what you
   dropped and why, and what is still uncertain.
