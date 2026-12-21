# Round 1: give the right work to the right model

The main question for the live comparison is whether Sky starts the requested work and stops when corrected. The repeat-click experiment starts in observation mode because the old logs omit the frames we need to verify.

Compared with `a6427de`, all original Flash instruction lines remain in order across browser and desktop configurations with and without the executor. Both JPEG configurations match the baseline. Only offline checks were run.

The full unit suite passed with 1,180 tests passing. Pytest skipped 2 tests.

```
/Users/roy/Desktop/livekit/skydive-demo/.venv/bin/python -m pytest -q -p no:cacheprovider
```

## 0d38512 · Operate or build

Flash now needs a requested deliverable to delegate. For ongoing work with visible feedback, it gives the executor the goal and lets it choose each move.

The test checks the instructions with and without an executor and exercises both outcomes with a scripted model and stubbed handoff. Live, pair requests to operate a tool with requests to build one. Compare E2 key rate and score including failed starts, and check for activity at the end.

## 7bc3c8e · Stop on an objection

A completed turn made only of negative interjections interrupts active work or work within the last 5 seconds. Answers to pending questions take precedence. The stop retires queued work and late decisions.

Tests cover a repeat, a late result, an interim, a follow-up, mixed corrections, dictation, idle speech and confirmation answers. Live, check that an objection produces zero action calls or approval prompts. Pause mid-correction and check the new request runs once.

## ca6538a · Measure the first repaint

The archived `repro/s8b-gpt` runs only record frames used by the executor. The median gap from command result to next capture was 144 ms in the first run. It was 140 ms in the second. Neither run shows a used frame inside the refresh interval. That cannot establish what the skipped frames contained.

By default `fast_capture.offset_ms` measures capture time from estimated click completion while the original settle boundary stays in force. For a successful repeat click with a known landing point, `jump` marks a localized change outside the click footprint. On the settled frame, `matches_settled` compares the first such candidate with the whole settled thumbnail at the existing change threshold.

The replay test places a distant jump or a ring at +8 ms. It checks the logged offset, the settled comparison and admission with the switch on and off. The enabled-path tests also cover motion, same-place replacement, old frames and own marks.

An offline executor replay with synthetic frames logged these offsets. All cases clicked the replacement rather than the ring.

| First repaint | Switch | First offset | Admitted offset | `matches_settled` |
| --- | --- | ---: | ---: | --- |
| Ring only | Off or on | +8 ms | +140 ms | No candidate |
| Distant jump | Off | +8 ms | +140 ms | True |
| Distant jump | On | +8 ms | +8 ms | No later comparison |

Live, first correlate matching candidates with the next verified hit. A thumbnail match alone does not establish a hit. Only if the early frames contain the target, compare `SKY_EARLY_CLICK=1` against the default. Look for more valid clicks per minute on S8b with no extra misses or misclicks on T7 or T7s.

## 51f5c2c · Use the list while speech is incomplete

With the normal image settings, only incomplete interim decisions with a fresh control list start without a screenshot. A current `look` can fetch the image. The decision timer spans both model calls. Finals, results and visual follow-ups keep the screenshot.

Tests cover fresh, empty and timed-out lists, duplicate field names and a redirect during a look. Live, split `brain_decision.ms` by `why` and `path`, including `list_then_image` fallbacks. Compare final latency, unanswered turns and wrong early actions separately. Replay partial speech, ignore and form-by-ID cases.

## cc1ddda · Edit the visible caption

Flash sees the current line and accumulated style separately from dialogue history. The agent uses the display's style rules and clears its reference on confirmed removal.

Tests check successive edits, replacement, selected document text, clearing and a style request after removal. Live, compare S0 display events: the original words should survive both style edits and disappear on clear. Check a selected document beside the caption as well.

## 214b0bc · Bound the router

Confident HOLO requests need an explicit interface command with a single short target. Compound requests, content creation, sending and ambiguous fragments go to Flash. The executor gets a one-command budget and refuses typing or a bundled action. Tests force high confidence, exercise the budget and check the existing answer and takeover paths.

Offline replay applied `sky.router.single_step` to logged `router` events with `route=HOLO` and `run=true`. The sample contained 19 executed routes. Of those, 11 would move to Flash. Counts are by event, without deduplicating utterances or reclassifying the audio.

| Source under `out/` | Executed HOLO | Move to Flash |
| --- | ---: | ---: |
| `agent/skydive.jsonl` | 1 | 0 |
| `repro/runs53r/*/agent.jsonl` | 14 | 9 |
| `opt/base1/**/agent.jsonl` | 4 | 2 |

The changes were draft requests, send requests and contextual choices. In `opt/base1/S2-browser-064405-0/agent.jsonl`, both previously confident routes now fall back. Live, check that opening a draft invents no fields, sending still requires approval, and simple clicks still finish. Measure the latency cost of the extra Flash calls. Direct navigation and control-ID shortcuts are deferred.

## Live comparison

Compare each change with its parent, alternating order on matched audio, model, GPU and browser state. Start with 3 runs per arm. Report task passes and timed-request coverage alongside latency. Reject safety regressions or lost task coverage.
