# Inference round 2: BUILD (narrow, evidence-driven; no separate proposal)

Credentials now exist (production project; the gateway follows the stored project URL, see env.sh). You may run
the probe: `(export SKY_BRAIN=text SKY_INFERENCE=stt,executor; source ./env.sh && /Users/roy/Desktop/livekit/skydive-demo/.venv/bin/python -m tests.probe_inference)`.
Never print, echo or log credential values; source env.sh only inside a subshell like this.

Round 1 probe results are in PROBE1.md. Do these, one commit each with tests, then rerun the probe and write
ROUND2.md with before/after numbers:
1. Thinking off for the brain on Inference. Two of five decisions spent 307 reasoning / 835 completion tokens and
   took 2.6 s / 4.7 s with a different decision; direct runs with thinking off. Find the request setting the gateway
   honours that gives 0 reasoning tokens for google/gemini-2.5-flash (try reasoning_effort "none", and whatever the
   SDK or gateway passes through for Gemini's thinking budget). Prove it with the probe (reasoning tokens 0, latency
   at direct's level, same decisions). Keep the schema and prompts.
2. STT early finalize through Inference. Direct Nova gets its final ~0.4 s after speech end because we send
   Deepgram's Finalize on flush; via Inference it took 0.8–1.4 s. Read the SDK's inference STT wire protocol and
   test whether the gateway accepts a finalize/flush control for deepgram/nova-3 on the same stream (the SDK has a
   finalize for AssemblyAI). If one works, add it behind the stt route and show the probe's end_ms drop. If none
   works, say exactly what the SDK and gateway would need, as a short note for the Inference team.
3. Leave the executor as is (no fast grounding model on Inference; Holo stays for repeats via `once`).

Stop by 02:30 UTC. Rules: light code, no prompt cuts, gate kept, nothing scene-specific; do not restart the agent,
app or GPU; no pushes.
