# Probe 1 (00:45 UTC 12-22), tests.probe_inference on reconstructed replays from out/opt/final/A/run1
Gateway agent-gateway.livekit.cloud (production project test-g1di04u9).
STT nova-3 via Inference, same stream: audio end → last final 1359 ms and 811 ms (direct with Finalize ≈ 410 ms).
Brain gemini-2.5-flash, 5 decisions: direct 989–1207 ms; Inference 899–1174 ms on 3 matching cases, 2605 ms (307
reasoning tokens, different decision) and 4658 ms (835 completion tokens, different decision).
Executor first content: Holo (logged) 103–165 ms; via Inference gemini-2.5-flash 347–834, gemini-2.5-flash-lite
613–1251, gpt-4.1-mini 636–1571, gpt-4.1-nano 1500–2725 ms. Agreement with Holo is a weak signal (reconstructed).
