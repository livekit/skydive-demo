# Skydive optimization

The duplicate speech starts upstream of Deepgram. The agent now owns one mic listener, sends smaller Flash requests and takes the first useful repaint after a repeated action. Offline replay shows faster repeat loops. Live latency and current-branch task accuracy still need a run by the lead.

## Evidence

1. Speech. In `out/agent/skydive.jsonl` from 13:24 through 13:36 UTC, 295 adjacent mic onsets were less than five milliseconds apart. Their median separation was 0.16 ms. Lines 80322–80337 show paired onsets and interims before either VAD end. The duplicate finals lagged by a median of 128 ms. This points to overlapping consumers. The old subscription handler started one per callback without cancelling its predecessor. The log lacks track IDs, so it cannot distinguish duplicate callbacks from overlapping replacement tracks. `tests/test_mic.py` verifies one active consumer through replacement and zero after removal. `mic_change` now records track IDs.
2. Flash. The combined `SYSTEM` and `DO` strings shrank from 7,451 characters to 5,714 in `sky/text_brain.py`. On a synthetic inbox frame the JPEG went from 141,653 bytes to 88,539 bytes. Median encode time fell from 5.85 ms to 5.12 ms. An interim overtaken during capture now costs zero model calls. The live Flash baseline was 1.6 s. Payload savings alone cannot predict service latency or image readability.
3. First Holo action. All 23 rejected HOLO candidates in the same log window were below threshold. The highest confidence was 0.78 against a cutoff of 0.907. None was a simple click. The explicit game request at 13:25:34 prompted a Flash decision taking 1.92 s. `tests/test_router.py` verifies that request now goes through the normal goal queue without a final Flash call on a freshly listed 2048 page. General `do` latency remains unmeasured after the change.
4. Moving button. Synthetic throughput rose from 176 to 292 clicks/min. The executor no longer waits for a second frame when a target jumps outside the click area. The ring and moving-target checks still apply.
5. Repeated arrows. Synthetic throughput rose from 2.66 to 4.88 keys/s. A key can use a changed frame immediately. A still board gets the usual paint allowance. `tests/test_fast.py` checks the last four effects.
6. Task outcomes. Run `python -m tests.scenes --eval DIR` on a scene output directory. It rejudges saved page and client evidence by scene and mode, separating the common latency bar from task success. Run errors count as failures. Skipped scenes have no run. The median pools timed requests only. Historical browser results under `out/repro`:

   | Directory | Task passes | Timed requests | First action p50 |
   | --- | ---: | ---: | ---: |
   | `runs` | 3/45 | 251 | 1.02 s |
   | `runs-ctx` (email) | 1/5 | 5 | 1.25 s |
   | `runs-2048` (game) | 2/2 | 2 | 2.58 s |

7. Scroll. `scroll down 2 #12` wheels over the listed element without clicking it. The headless browser test moves only the sidebar. The mocked Mac test checks pointer placement and rejects a replaced target. Physical Mac scrolling still needs a live check.

## Measurement notes

The final `/Users/roy/Desktop/livekit/skydive-demo/.venv/bin/python -m pytest -q -p no:cacheprovider --tb=short -rs` run passed 1,161 tests. The two opt-in tests for real Mac capture and Claude Code were skipped.

The cadence comparison used `2f40ad6` as the pre-loop baseline. A simulated feed offered frames at 30 Hz. The target alternated between distant positions after each successful command. The fake model took 176 ms per click or 200 ms per key. Rates use the elapsed time between the first and last of ten sends with no RPC delay. These are loop measurements, not S8b results.

The JPEG probe encoded a synthetic 1440×900 RGBA frame with repeated inbox text using LiveKit `images.encode`. Each setting ran 21 times. The old low-resolution preset used quality 70. The new preset uses quality 65.

## Decisions I made for you

1. Keep early finalization and fix listener ownership. Text deduplication would suppress deliberate repetition.
2. Keep screenshots on each default decision and preserve final-call priority.
3. Keep the confidence cutoff and restrict the local game route to explicit requests on a fresh matching page.
4. Shorten click settling only when the computer reports where it landed.
5. Keep repeat memory and avoid treating key effects as cursor marks.
6. Require one correct unsent draft for email. For gameplay require a positive score, sustained arrow throughput and varied directions near the end.
7. Use an element inside the requested pane as the wheel anchor. The confirmation gate is unchanged.

## Lead handoff

Run the live scenes against this branch into a fresh directory, then use `--eval` on that directory. Check mic changes alongside duplicate finals, Flash timing and screenshot readability, speech-to-first-action latency, S8b misses and the desktop sidebar. No live service was restarted.
