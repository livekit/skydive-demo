# Review of PROPOSAL.md (Inference round 1) by Claude

Approved, build in this order on inf-r1, one commit each with its test (all offline, no network, no key):
1. The switch: SKY_INFERENCE (unset/0 direct; 1 all; or a subset of brain,stt,executor; once = executor for one-off
   goals only, Holo kept for repeating ones). Log resolved routes at readiness; a failed selected route is visible,
   never silently direct. Worker side only: do not change app/Skydive.swift this round.
2. Credentials in scripts/await_keys_and_start_agent.sh (and env.sh): Keychain sky-demo-livekit-inference-key /
   -secret → LIVEKIT_INFERENCE_API_KEY / _SECRET, LIVEKIT_INFERENCE_URL staging gateway, only when SKY_INFERENCE
   asks for it; never printed, never in argv or on disk. Without the key the worker still starts direct and says so.
3. The brain on inference.LLM as in your table (fresh ChatContext, image low detail, json_schema not strict,
   temperature/max_tokens, timeout 10 s, no retry, the bounded fallback list, reasoning probe at warm-up, usage).
4. STT on inference.STT with your extra_kwargs, behind the switch, labeled as endpointing-only (no early finalize).
   No private SDK controls. Keep the direct STT path untouched.
5. The executor on inference.LLM: swap the model call in step/locate, model from SKY_INFERENCE_EXECUTOR_MODEL
   (default google/gemini-2.5-flash-lite), same Step contract, temperature 0, newline stop, token caps.
6. tests/probe_inference.py: one command I run the moment the key exists. It needs no agent or GPU: (a) STT: stream
   a recorded WAV through inference.STT and report time from audio end to final, and whether a second utterance on
   the same stream works; (b) brain: 5 recorded decisions (prompt + JPEG from out/opt runs) through inference.LLM
   vs the direct genai call, time to valid JSON and agreement; (c) executor: recorded frames + goals through each
   candidate model vs Holo's logged answers, first-content and complete-step times and agreement. Print a table.
7. Offline tests with fakes as you listed.

Stop building by 02:30 UTC; write and commit ROUND1.md. Rules as before (light code, no prompt cuts, gate kept,
nothing scene-specific); do not restart the agent, app or GPU; no pushes.
