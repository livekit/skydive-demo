# Sky on LiveKit Inference

Keep direct as the default. The demo target is a text worker that can hear, decide and act with only Inference credentials and no GPU. Start with the brain. Nova needs a real midstream finalize, and the executor has to beat a moving screen. Neither is established by the SDK model list.

| Order | Change | Value | Risk and release condition |
|---|---|---|---|
| 1 | Flash brain | Moves every visual decision while keeping the model | Medium. Verify schema, small text and decision time. |
| 2 | Nova transcription | Removes the other provider key | High. Probe finalize first, before investing in integration. |
| 3 | One-off actions and visual lookup | Covers most executor functions without Holo | Medium. Require correct targets and confirmations. |
| 4 | Repeating actions | Removes the last GPU dependency | Highest. Require fresh clicks and timely key presses under motion. |

SDK references below are relative to `.venv/lib/python3.12/site-packages/livekit/`. They describe client behavior, not staging availability or measured gateway speed.

## Select the route at worker startup

Use one variable, `SKY_INFERENCE`. Unset or `0` means direct. `1` means all stages. For experiments accept a comma-separated subset of `brain,stt,executor`, with `once` in place of `executor` for the hybrid below. Reject unknown combinations. Require `SKY_BRAIN=text` for these runs because `sky/agent.py:971–1026` otherwise selects Google Realtime. Log resolved routes and model names at readiness and on fallback.

Share the credential selection between `scripts/await_keys_and_start_agent.sh` and `env.sh` used by `run.sh`. With tracing off, capture `security find-generic-password -s <service> -w` by command substitution inside the worker launcher. Map `sky-demo-livekit-inference-key` to `LIVEKIT_INFERENCE_API_KEY` and `sky-demo-livekit-inference-secret` to `LIVEKIT_INFERENCE_API_SECRET`. Require both nonempty before exporting to the worker. Retry missing entries in the existing wait loop before touching the running worker. Fail a one-shot launch with just the missing service name. Never print values, dump the environment, pass secrets in arguments or write them to disk.

Set `LIVEKIT_INFERENCE_URL=https://agent-gateway.staging.livekit.cloud/v1` for the experiment. Keep local room credentials separate. `agents/inference/_utils.py:103–137` and `stt.py:976–995` otherwise allow fallback to the room keys. STT converts HTTPS to WSS itself. Fetch Gemini and Deepgram keys only for stages still direct. A failed selected route must be visible, never silently served direct.

For full executor mode skip both the app's GPU launch (`app/Skydive.swift:215–217`) and the worker's `server_url()` and `_follow_gpu()` attachment paths. Otherwise an old URL or a later GPU could replace the experiment. Warm the selected Inference model instead of polling Modal health. Register client cleanup on shutdown.

## Hear the last word

In `sky/agent.py:_instant_stt`, import `inference` from `livekit.agents` and select this constructor in the STT arm:

```python
inference.STT(
    model="deepgram/nova-3", language="en-US", sample_rate=16000,
    extra_kwargs={"interim_results": True, "endpointing": 100,
                  "punctuate": True, "smart_format": False, "filler_words": True},
)
```

`agents/inference/stt.py:114–120,1896–1930` puts the provider options in `settings.extra`. `endpointing` is in milliseconds. The other settings match `plugins/deepgram/stt.py:88–99`. Keep the mono audio pump, local quiet detection after 100 ms, Silero fallback and optional turn detector. Have both silence paths share the same once-per-utterance guard, setting it on either flush and resetting on new speech.

**The constructor alone loses early finalization.** The direct plugin drains PCM and sends `Finalize` on flush (`plugins/deepgram/stt.py:655–672`). Inference drains PCM, but only external AssemblyAI turns send `session.finalize` on that sentinel (`agents/inference/stt.py:970–972,1655–1670`). Ending input finalizes the stream and stops accepting audio. Nova's endpointing timer is not an equivalent acknowledgement.

Test whether staging can finalize Nova and accept the next utterance on the same socket. If supported, request an opt-in public Nova manual-flush path in the SDK that drains audio before sending the control. If unsupported, gateway support is needed too. Until verified, run endpointing alone only as a labeled diagnostic and keep STT direct for the demo. Don't close the stream per sentence or inject private SDK controls.

Keep `on_transcript` driven by interim and final text. Inference emits `END_OF_SPEECH` after a speaking final and can omit an empty trailing final (`stt.py:2042–2096`). Keep EOS log-only, including when it has no alternatives. Preserve `final_at`, `interim_at` and the quiet timeout in `sky/agent.py:326–348,939–954`. Record `flushed_at` for a real finalize request only. A final arriving before quiet with no later acknowledgement can otherwise force the entire timeout. Never turn silence or EOS into invented final words.

## Decide from the same screen

Select the transport at `sky/text_brain.py:start`. Keep `Flash`'s callable contract, warm-up, `set_executor`, full prompts, image policy and the existing concurrency and stale-decision checks. The current call is **not streaming**: `Flash.__call__` awaits `generate_content` then parses `r.text` once. Preserve that decision boundary.

| Direct behavior (`sky/text_brain.py:190–293`) | Proposed `inference.LLM` call |
|---|---|
| System instruction and user parts | Fresh `llm.ChatContext` per decision. Add the current system message and one user message containing the prompt followed, when present, by `llm.ImageContent(image="data:image/jpeg;base64,…", inference_detail="low")`. Use `auto` outside low mode. Preserve the `look` second pass. |
| JSON with optional fields | Pass `response_format={"type":"json_schema","json_schema":{"name":"sky_decision","schema":schema(executor)}}` to `.chat()`. Keep `do` conditional. Avoid strict mode that would require optional fields. Probe `{"type":"json_object"}` only on schema rejection. Check kind and action payload locally before applying either result. |
| Generation and timeout | Pass `extra_kwargs={"temperature":0.2,"max_tokens":1024}` and `conn_options=APIConnectOptions(timeout=10, max_retry=0)`. Bound the whole decision including fallback with `asyncio.timeout(10)` since transport timeouts can reset between reads. |
| Complete result and usage | Use the stream as an async context manager. Join nonempty `chunk.delta.content`, collect `chunk.usage` separately and parse once on clean completion. Preserve prompt, reasoning and completion counts where reported. Drop malformed, interrupted or superseded decisions without acting. |

`agents/inference/llm.py:572–644,697–792` streams Chat Completions and includes usage. `agents/llm/utils.py:to_openai_response_format` passes a dictionary through unchanged. `agents/llm/_provider_format/openai.py:164–182` sends image `detail`. It does not guarantee Gemini's `MEDIA_RESOLUTION_LOW`. Keep identical JPEG bytes and compare image tokens, small-label errors and latency. Higher resolution may cost time, lower resolution may hide icons. Sky's direct probe attributed about 250 ms to adding a small screenshot (`sky/text_brain.py:31–35`), not to the gateway.

Thinking is the other uncertainty. Direct tries budget zero, then `MINIMAL`, then provider defaults before relaxing the schema. The SDK maps `reasoning="minimal"` to `reasoning_effort`, with no native guarantee of a zero Gemini budget (`agents/inference/llm.py:253–266,439–462`). Probe minimal then omitted for each format at warm-up. Compare reasoning tokens, truncation and time to valid JSON. Extra thinking can consume the output budget before the action arrives. JSON-only mode can increase invalid actions even when parsing succeeds.

Keep `SKY_TEXT_MODEL` first if it names a Flash model, normalize the `google/` prefix and deduplicate. Follow direct order: `google/gemini-2.5-flash`, `google/gemini-3.5-flash-lite`, `google/gemini-3.1-flash-lite`, `google/gemini-2.5-flash-lite`. The second is absent from `agents/inference/llm.py:333–343` and should be skipped unless verified on staging. `3.5-flash` is a different model. Replace GenAI discovery with this bounded list. Cache accepted settings per model, advance on model-not-found or exhausted capability rejections, and surface auth, quota and transient failures. Never treat a bad user request as grounds to downgrade a known working configuration.

## Act before the screen changes

Try `google/gemini-2.5-flash-lite` first for fast visual commands and `openai/gpt-4.1-mini` as an independent grounding comparison. Test `openai/gpt-4.1-nano` for speed on IDs and keys, then check its points separately. Use `google/gemini-2.5-flash` as the accuracy control. These are candidates from `agents/inference/llm.py:305–307,333–343`. Verify image input and stop support with actual requests before ranking them.

Budget roughly 200–500 ms to first content for the speed candidates and 300–800 ms to a complete short step. Allow up to a second for the accuracy control. These are planning estimates, not benchmarks. Holo's reference is about 100 ms to first token and roughly 160 ms per look (`sky/fast.py:113`). Compare like clocks. A repeat click expires **600 ms after capture**, including frame delivery and JPEG time, not after the request starts (`OLD_S`, `_loop`). Even a correct model may miss most targets.

Reuse `FastExecutor` and swap the model call at `step` and `locate`, including `by_sight` retries. Translate `messages()` in order, retaining context, history, JPEG, marks and every prompt variant. Keep temperature zero and the newline stop. Keep the command cap of 20 tokens and the locator cap of 24. Omit vLLM's `chat_template_kwargs`. Return the same `Step` with first content, completion time, usage, raw reply and `normalize` output. Reject incomplete commands. Keep the locator's quoted icon reading for confirmation.

One-offs prefer listed `#id` targets. Repeats get no list and use the existing browser commands or desktop `POINTS` with normalized X then Y. Test `press` keys as well as clicks. Keep frame replacement, age and movement checks, pause, stop, takeover and stuck limits. Every action still goes through `ctrl.send` and the computer's `needs_ok` gate (`sky/fast.py:505–594,632–660`). No prompt cuts or scene-specific routing.

If only repeats miss the budget, select `once` explicitly. Route by `repeat` at goal start, keeping direct Holo for repeating goals alone. If unavailable, report the blocked goal. Never replay a possibly sent action on another backend. Label this hybrid and reserve the full-Inference claim for runs with no direct calls.

## Evidence required to switch

Before keys arrive, use fake transports and recorded inputs with network disabled:

- Feed clean, noisy and closely spaced utterances through fake audio and VAD. Capture WebSocket writes to distinguish an audio drain from a real finalize. Check tail-before-control order, one request per turn, a second turn on the same socket, early or empty finals, EOS without words and no duplicate dispatch. Pin today's Nova limitation explicitly.
- Capture serialized chat requests with and without images and an executor. Split JSON across chunks, end with usage only, then simulate refusal, timeout, cancellation and invalid output. Check fallback order, cached settings and zero actions from partial or stale replies.
- Replay identical frames and marks through both executor paths. Score correct ID, point inside target, key and stop behavior. Inject moved targets, delayed replies, takeover and a risky icon requiring confirmation. Stub Keychain with dummy values and assert missing credentials block startup, logs contain no values and full mode never constructs a direct client or attaches a GPU.

Once credentials exist, smoke-test each capability on staging, then compare direct, each isolated stage, and full Inference. Use the hybrid only to diagnose a repeat regression. Configure the **worker** for each arm. `tests/scenes.py:656–677` uses an already-running worker, so setting the switch on the scene command alone cannot change routes. Use one worker at a time, the same revision, scripted audio, browser state and image settings. Alternate arm order across batches and separate cold starts from warmed calls.

For each arm and batch, use a fresh output directory. Example for the direct baseline:

```sh
python -m tests.scenes S0 S1 S2 S3 S5 S7 S8 S8b E1 E2 --mode browser --runs 3 --out out/repro/direct-a
python -m tests.scenes --eval out/repro/direct-a
```

Compare passes and first-action median per scene and overall. Check expected run counts and timed requests so skipped scenes or absent actions cannot improve latency. `evaluate()` separates task success from latency (`tests/scenes.py:776–806`). Compute p95 from raw timings and inspect failures against saved state.

Trace quiet-to-final, missing last words and timeout waits for STT. For the brain record first content, complete valid decision, tokens, fallback and rejected JSON. For the executor record capture-to-send, first content, complete step, acknowledgement, stale drops, wrong targets, duplicates and successful hits per opportunity. Supplement browser runs with timed moving-target and repeating-key replays, including desktop point mode.

Promote only with no safety bypass, no lost or duplicated commands, no drop in per-scene task passes or repeat hit rate, and no hidden direct traffic. Proposed first-action tolerance is 100 ms at the median and 200 ms at p95 versus direct. Require repeat-click p95 capture-to-decision below `OLD_S` including discarded attempts. Repeat borderline batches before changing the default. If a gate fails, keep direct and use the isolated arm to identify the cost.
