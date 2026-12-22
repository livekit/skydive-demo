# Sky on LiveKit Inference, round 1

The worker can now hear, decide and act through Inference. Keep direct as the default until the live comparison passes. The offline suite passed 1,263 tests. It skipped 2. No staging measurements were taken.

## Run the probe

From this worktree, run this command in Bash once the staging Keychain pair and direct Gemini key are available. It needs no agent, room or GPU.

```bash
(
  export SKY_BRAIN=text SKY_INFERENCE=stt,executor
  source ./env.sh && /Users/roy/Desktop/livekit/skydive-demo/.venv/bin/python -m tests.probe_inference
)
```

The selector loads Gemini for the direct reference and skips the direct Deepgram key. The probe calls both brain transports explicitly. The launchers read `sky-demo-livekit-inference-key` and `sky-demo-livekit-inference-secret` into `LIVEKIT_INFERENCE_API_KEY` and `LIVEKIT_INFERENCE_API_SECRET`. They set `LIVEKIT_INFERENCE_URL` to `https://agent-gateway.staging.livekit.cloud/v1`. An incomplete pair announces direct worker startup. The live probe requires the pair.

The replay is reconstructed. The recordings contain no original JPEGs or complete prompts. The probe estimates frame time from the WebM duration and original modification time, crops the screen, and rebuilds context from logged speech, commands and element lists. It uses the first eligible unlisted executor step per run. Video delay, missing context and moving targets limit what agreement can tell us.

The default input is `out/opt/final/A/run1` in the checkout containing the virtual environment. Use `--runs PATH` for another batch with the original video timestamps. To verify inputs without credentials:

```bash
/Users/roy/Desktop/livekit/skydive-demo/.venv/bin/python -m tests.probe_inference --offline
```

- Speech: the replay streams 2 recorded turns with silence on one Nova stream. `end_ms` measures from the audible end to the last nonempty final. Check both transcripts, especially the last words. A missing final within the silence window is a failure.
- Brain: both warmed routes get the same prompt and JPEG for each of 5 decisions. `end_ms` includes parsing and validation. `match` compares the full decision without usage. The direct call is nonstreaming.
- Executor: the probe compares 4 candidates against logged Holo commands. `first_ms` starts at request dispatch and ends at first content. `end_ms` ends at the complete step. Exact normalized agreement is a diagnostic, not a target-hit score. Inspect invalid replies and error rows before comparing times.

## Select a worker route

Set `SKY_BRAIN=text` and `SKY_INFERENCE` on the worker before launch. The scene command uses an existing worker. Check `agent_ready.routes` and model warm-up events for every arm.

| `SKY_INFERENCE` | Worker behavior |
|---|---|
| unset or `0` | Direct providers and Holo when available |
| `brain` | Flash via Inference, preserving complete prompts, image policy and conditional action schema |
| `stt` | Nova via Inference, endpointing only |
| `executor` | Inference steps and visual lookup, no worker GPU discovery or attachment |
| `once` | Inference one-offs and lookup, Holo repeats only. Unavailable Holo blocks repeats |
| `1` | All stages through Inference |

Combine stages with commas, substituting `once` for `executor` when diagnosing repeats. The app's GPU launcher is outside this worker experiment. A selected route failure is logged and never retried on a direct provider.

Flash tries minimal reasoning and then provider defaults. It relaxes the schema only on schema rejection and caches accepted settings. A decision has a 10-second deadline across capability probes. Check `text_model_config`, `text_model_refused`, `text_model_inference` and `brain_error` for model changes, reasoning, usage and failures.

`SKY_INFERENCE_EXECUTOR_MODEL` defaults to `google/gemini-2.5-flash-lite`. The SDK serializes images first within a message, so the executor sends the goal in a preceding user message. Missing completion usage or a capped reply blocks dispatch because the SDK hides the finish reason. Visual retries still go through the computer's confirmation gate.

## Live A/B gates

Alternate direct, isolated stages and full Inference on the same revision with matching browser state, recordings and image settings. Separate cold starts from warm calls. Use fresh output directories. Example for a direct worker:

```bash
python -m tests.scenes S0 S1 S2 S3 S5 S7 S8 S8b E1 E2 --mode browser --runs 3 --out out/repro/direct-a
python -m tests.scenes --eval out/repro/direct-a
```

- Count expected runs and timed actions, including skips and missing actions. Require no drop in per-scene passes. Allow at most 100 ms added median first-action time. Allow at most 200 ms added at p95.
- Check quiet-to-final delay, clipped words, duplicate dispatch and timeout waits on clean, noisy and closely spaced speech. The SDK socket test shows that Nova flush drains audio without sending a midstream finalize. Keep direct STT for the demo until live endpointing passes.
- Compare first content, valid decision time, image and reasoning tokens, rejected JSON, small-label errors and stale decisions. Verify full mode has no direct traffic.
- Replay moving clicks and repeating keys, including desktop points. Track capture-to-decision, capture-to-send, acknowledgements, drops, duplicates, wrong targets and hits per opportunity. Require repeat-click p95 capture-to-decision below 600 ms including discarded attempts. Require no drop in hit rate.
- Reject any lost or duplicate command, takeover failure or confirmation bypass. Exercise stop, pause, changed targets and risky icons. Repeat borderline batches before changing the default.

## Offline check

```bash
/Users/roy/Desktop/livekit/skydive-demo/.venv/bin/python -m pytest -q -p no:cacheprovider tests
```
