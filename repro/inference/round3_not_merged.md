# Inference replay, round 3

The Inference brain sent ongoing work to the one-off executor because it omitted the stop flag. After the change it chose repeat mode in all 10 replays of the failing final turn. The old route never chose it.

## What changed

The SDK reordered the request. Direct sends the prompt followed by the screenshot. In `livekit-agents` 1.9.6, `to_provider_format("openai")` puts the image first within a message, even when the chat context has text first. `InferenceFlash` now sends consecutive user messages to preserve the order, as the executor already does. The system instruction stays separate.

Order improved both the decision and the goal. With separate messages, every goal mentioned arrow keys. With the old layout, none did. Reversing the parts on direct still produced the repeat flag every time, so order alone does not explain the difference between providers. Splitting messages also changes the turn boundary.

The old schema allowed a silent routing error. A missing `until_stopped` means false to the controller, even when the user gave no stopping condition. Inference now requires an explicit boolean whenever the executor is available. This applies to all structured decisions, though only `do` uses it. The schema asks for a choice rather than forcing true. The JSON-only fallback cannot enforce this requirement.

## Replay

I reconstructed the first complete decision from `inf-ab1/B/run1/E2-browser-174652-0/agent.jsonl`, sequence 4. I used the logged transcript and element list, an empty timeline, idle status and no caption. `tests.probe_inference.frame_at` recovered the screen from `voice-page.webm` at the logged frame time. Both routes got the same `SMALL` JPEG. The original JPEG and full prompt were not saved. The reconstructed baseline matched the logged gateway input count of 2,781 tokens.

Each row uses Gemini 2.5 Flash with thinking off. Temperature was 0.2 unless noted. Rows change only the stated settings relative to that route's baseline. I rotated call order and reran rate-limited requests at a slower pace. Every completed response was a `do`. Every miss omitted the field.

| Route | Variant | `until_stopped: true` | Prompt tokens | Median ms |
|---|---|---:|---:|---:|
| Direct | Low, text first, JSON schema | 10/10 | 2763 | 1066 |
| Direct | Default resolution | 10/10 | 3610 | 1185 |
| Direct | No image or screenshot cue | 10/10 | 2499 | 718 |
| Direct | `response_schema` instead of `response_json_schema` | 10/10 | 2763 | 1012 |
| Direct | Image first | 10/10 | 2763 | 1087 |
| Direct | Image first, default resolution | 10/10 | 3610 | 1163 |
| Inference | Low, original single user message | 0/10 | 2781 | 529 |
| Inference | Auto detail | 1/10 | 2781 | 530 |
| Inference | No image or screenshot cue | 5/10 | 2515 | 397 |
| Inference | Temperature zero | 0/10 | 2781 | 496 |
| Inference | Describe ongoing vs finite in boolean schema | 1/10 | 2781 | 511 |
| Inference | Move boolean immediately after kind | 0/10 | 2781 | 510 |
| Inference | Explicit `propertyOrdering` | 0/10 | 2781 | 503 |
| Inference | Require boolean | 10/10 | 2781 | 528 |
| Inference | Require and describe boolean | 10/10 | 2781 | 509 |
| Inference | Prepend system text to user prompt | 10/10 | 2777 | 505 |
| Inference | Separate text then image | 9/10 | 2786 | 562 |
| Inference | Separate text then image, require boolean | 10/10 | 2786 | 534 |

The SDK sent the same JPEG data URL with the requested detail. Changing detail did not change gateway token usage, while direct's default resolution cost 847 more tokens than low. Token counts cannot establish what pixels or schema the gateway forwarded. The behavior shows that the required field mattered much more than its description. Moving instructions into user content also recovered the flag but lost the system role.

## Executor

The corrected decision bypasses Flash Lite under `once`. The controller passes `repeat=True` to `FastExecutor._route`, which selects Holo. `test_once_and_late_holo` covers that path offline. This replay did not measure gameplay or a live pass rate.

Flash Lite still chose `press enter` in 10/10 isolated replays of the misrouted goal. I used the recorded goal, element list, executor JPEG and `MARKS` instructions. The controller includes the just-closed transcript in both recent history and current words. Reproducing that duplication matched the logged 888 input tokens. With the words included only once, every reply clicked the board center instead.

There is a separate one-off problem. In the recorded drawing session the executor tried to click “Stop session” on 5 drawing goals. The safety gate held the action. I would compare Holo and Flash Lite on recorded finite tasks, scoring whether the first step advances the goal and whether it triggers an unrelated confirmation. Use Holo for one-offs if it wins that comparison. No executor change in this round.
