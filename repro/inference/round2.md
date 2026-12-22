# Inference replay, round 2

The long Flash pauses disappeared, and Nova returned both transcripts sooner. Keep the direct default. Two executor goals still differed from direct, including a change in when to stop.

## Flash

`reasoning="none"` on the SDK client sends `reasoning_effort: "none"` for `google/gemini-2.5-flash`. All five responses reported zero reasoning tokens. The median validated decision took 683 ms through Inference. Direct took 755 ms.

| Reconstructed case | Direct ms | Inference ms | Reasoning tokens | Completion tokens | Full decision match |
|---|---:|---:|---:|---:|---|
| E1 | 707 | 693 | 0 | 12 | Yes, act |
| E2 | 757 | 683 | 0 | 32 | No, do |
| S1 | 748 | 456 | 0 | 13 | Yes, act |
| S2 | 755 | 593 | 0 | 12 | Yes, act |
| S3 | 927 | 738 | 0 | 35 | No, do |

In [the first replay](probe1.md), the slow decisions took 2,605 and 4,658 ms. The first reported 307 reasoning tokens. The second used 835 completion tokens. Exact agreement stayed at three of five despite matching every decision kind.

The differences can change behavior. In a separate paired check, direct set `until_stopped: true` on both goals. Inference omitted it, giving the game a high-score stopping condition and choosing circles for the diagram. Adding `extra_body.google.thinking_config.thinking_budget: 0` alongside `none` did not restore the stop flags. The replay does not establish that the gateway forwards that extra field.

## Nova

The gateway accepted `session.finalize` twice on one stream. Both transcripts matched the recordings exactly. The probe sends the control after 100 ms of appended silence and measures from the audible end to the last nonempty final.

| Turn | Endpointing only, ms | Early finalize, ms |
|---|---:|---:|
| Can you hear me? | 1,359 | 250 |
| Write that in red. | 811 | 257 |

The earlier direct reference was about 410 ms. The replay uses known speech boundaries, so it does not test live silence detection.

In `livekit-agents` 1.9.6, Nova's public `flush()` only drains audio. The `stt` route queues the SDK's private `_STTControl` so buffered audio goes out before the control. The socket test checks ordering and reuse. The SDK could replace this workaround by supporting `external_endpointing=True` for Nova and sending `session.finalize` on midstream flush as it does for AssemblyAI.

## Executor

Keep Holo for repeats via `once`. The fastest Inference first content still arrived after the slowest logged Holo step.

| First content, ms | Round 1 | Round 2 |
|---|---:|---:|
| Holo, logged | 103–165 | 103–165 |
| Flash | 347–834 | 410–918 |
| Flash Lite | 613–1,251 | 577–859 |
| GPT-4.1 mini | 636–1,571 | 586–966 |
| GPT-4.1 nano | 1,500–2,725 | 1,583–3,022 |

`tests.probe_inference` used the production project gateway and the reconstructed recordings under `out/opt/final/A/run1`. These are paired replay timings, not a live browser pass.
