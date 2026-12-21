# Sky round 1: make the first action count

Start by fixing requests that produce the wrong kind of work. A failed game run produced no keys at all. A fast draft request filled in a recipient nobody named. For repeated clicks, the biggest measured delay is before Holo gets its next picture.

Ranked by likely gain per engineering hour, favoring completed tasks over faster mistakes. Hours exclude unattended runs. Targets are estimates against a paired control, not measured gains or additive forecasts. Paths below are relative to `skydive-demo/out/`. Scene line numbers refer to each run’s `agent.jsonl`. The fresh `opt/base1` examples are individual runs, not a finished baseline.

## 1. Distinguish operating software from building it · 1 h

The same request took opposite paths. In `repro/e2-gpt`, line 23 of `E2-browser-062332-0` chose `do`. The corresponding line of `E2-browser-062425-1` invented a programming task and chose `delegate`. The successful run’s `verdict.json` reports 3.65 keys/s. The other scored zero.

Add a positive requirement to Flash’s `delegate` instruction in `sky/text_brain.py`: the user must ask for a deliverable. Speed or autonomy describes how to operate the current interface. For ongoing interaction with visible feedback, use `do` with `until_stopped` and the user’s goal. Keep the executor responsible for each move.

Target M4 across all starts, including failures: raise the observed two-run mean from 1.825 to at least 3 keys/s. Aim for mean score above 900 versus 618. Expect no speedup once play starts.

Risk and test: legitimate automation requests could stop reaching the builder. Run paired requests for operating a visible tool and creating a tool that performs the same work. Check the chosen route with delegation stubbed, then compare repeated live E2 runs including failed starts and last-window activity.

## 2. Use the first frame that shows the next target · 3 h

The delay is mostly outside inference. In `repro/s8b-gpt/S8b-browser-062133-0`, the median gap from `cmd_result.ts` to the immediately following `fast_step.frame_ts` was 144 ms across 148 adjacent pairs. The second run measured 140 ms. Median JPEG-ready to first token for `why=new` was only 84 ms in the first run. Lines 24–25 show a typical gap.

`FastExecutor._loop` excludes frames for a refresh interval after the estimated click finish. A prompt repaint can fall inside that gap, leaving `BrowserBackend._heartbeat` to resend the page after 120 ms. First log capture offsets around the cutoff to verify that hypothesis. For successful repeat clicks with a known landing point, inspect frames from command completion onward. Admit an early frame only on a clear change outside the click footprint. Otherwise retain the existing settle boundary and recheck. Keep the own-mark, movement, age and client checks.

Target M3: recover about 50 ms per cycle and reach 205–215 valid clicks/min from 171–183. Drop the experiment if the earlier frames do not contain the target.

Risk and test: hover effects and fading rings can trigger false starts. Replay a distant jump just inside the cutoff, a ring alone, a spinner and a replacement at the same spot. Require no extra misclicks on live T7 and T7s alongside the S8b gain.

## 3. Keep the current caption when editing its appearance · 1.5 h

In `opt/base1/S0-browser-064204-0`, line 14 answered the user. Line 27 replaced the answer with a question while changing its color. Line 39 enlarged the wrong text. Line 52 returned empty `say`, which `_apply` ignores. All three edit checks failed.

Put the current caption and style in Flash’s status using the state already maintained for display. Specify that appearance-only edits return style without replacement text and removal uses `show.clear` with `caption`. Clear the active caption reference when removed. Keep historical dialogue in the timeline so a previous reply is not mistaken for a visible line.

Target M2: recover 2 of 3 browser caption runs by preserving the original words through successive edits.

Risk and test: an ambiguous edit may refer to a selected document instead. Test a caption beside selected text, explicit replacement, successive style changes and removal followed by another edit. Check client display events and timing with live Flash, since the existing unit test supplies ideal model answers.

## 4. Bound the router’s authority before increasing coverage · 3 h

Confidence does not bound the amount of work. `opt/base1/S2-browser-064405-0:13` routed a draft request directly to Holo at 0.969. Line 19 opened the composer. Line 23 confirmed an invented recipient was typed. Conversely, `agent/skydive.jsonl:93730` scored an explicit web address at 0.654. Flash spent 1,402 ms returning a plain `open` at line 93733.

Keep the global cutoff. Send compound or content-creating requests to Flash even when HOLO is confident. For a completed, standalone navigation command with an unambiguous literal or spoken domain, route straight to the existing `act` path. For a standalone click with a unique named control on a fresh list, use its ID through that same path. Fall back on ambiguity. Preserve the answer, interruption, pending approval and takeover checks. Measure candidate coverage in shadow mode first.

Target M1: save 1.0–1.4 s on eligible turns. Budget only 0–0.2 s off the pooled median until coverage is known. Target zero invented fields on draft opening, without counting a partial fix as an M2 pass.

Risk and test: a dictation fragment can look like navigation. Replay held-out completed turns including quoted commands, address corrections, duplicate labels and replies to questions. Verify a risky named control still requires spoken approval. Check that opening an empty draft leaves every field empty.

## 5. Treat a standalone objection as an interruption · 1 h

`agent/skydive.jsonl:64504–64515` shows a negative-only final transcript becoming a Discard draft click after 679 ms. The client correctly returned `needs_ok`. Nothing was discarded, but Sky asked for permission to do the opposite of what the speaker wanted.

After the pending-answer handler, treat a completed turn consisting solely of repeated negative interjections during recent work as a stop. Use the existing interruption path to retire queued work and late decisions. Leave mixed corrections, dictated content and answers to clarification questions with their current handlers. Do not promote an interim fragment to a stop.

Target M2: retain all control passes and recover at most 1 additional interruption pass per 45 runs. The direct acceptance criterion is zero action RPCs or approval prompts from objection-only turns.

Risk and test: a pause before a correction can cancel useful work. Replay a split correction with an in-flight result, an objection during repeat work, a declined confirmation and dictated negative text. Verify the next genuine request still runs once.

## 6. Try list-only Flash on partial speech first · 2 h

The brief reports M5 at 1,600 ms with images versus 640 ms with the list alone. In `agent/skydive.jsonl:93733–93735`, the interim call took 1,746 ms and arrived after the final had already sent the same navigation. In the fresh draft run, 54 decisions included only 14 complete decisions with nonempty speech.

In `TextBrain._decide`, try the existing list-first path only for incomplete interim snapshots with a fresh, nonempty control list. Keep `early()` as the execution limit. If Flash needs sight, use the existing image fallback only while the snapshot is current. Keep the normal screenshot for final turns, results, stale lists and visual follow-ups. Leave the prompt and image dimensions intact.

Target M5: reduce eligible interim p50 by 600–900 ms. Aim for a pooled reduction of 100–250 ms, counting both calls on fallback. Report final-turn latency separately so cheap discarded decisions cannot mask a slower M1.

Risk and test: a hidden dialog or missing row can make an otherwise valid field wrong. Cover duplicate fields, empty and timed-out lists, a superseded `look`, and partial speech redirected mid-request. Reject on any additional wrong early action or lost task pass.

## How to decide what stays

Run each change alone against the current screenshot and full-prompt control. For every prompt or image change, alternate live A/B order across the same browser scenes with matched model, GPU and audio. Start with 3 repeats per scene per arm. Repeat noisy game comparisons before deciding. Include off-script paraphrases and the prior ignore, partial-speech and form-by-ID regressions.

Use `python -m tests.scenes --eval DIR` per arm for M2 and pooled M1. Report timed-request coverage and unanswered turns alongside latency. Use the scene judges for valid click rate, key rate and score. Compute M5 from `brain_decision.ms` by reason and overall. Reject any safety regression, lost task coverage or gain that depends on a specific page, title or test utterance.
