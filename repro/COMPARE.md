# #56 LiveKit Skydive vs OpenAI Skydive and open-source clones (12-21)

Ours are our own measurements; others are self-reported or secondhand. Skydive publishes no speech-to-action numbers.

| Metric | Ours (LiveKit) | OpenAI Skydive | Open source |
|---|---|---|---|
| Screen change → click | 176 ms (T7, 12-20) | Fastest 178 ms, Default 276 ms (60 s square test, launch video via @alexmichael on X, secondhand) | OpenSkydive 112–150 ms per step (own claim, local GPU); old computer use ~4.5 s |
| Clicks per minute, moving target | 123–141 (S8b, button jumps when hit) | Default 210, Fastest 322 (same test) | rikinshah787 1442/min with no model in the loop |
| Simple command, speech end → action | 0.36 s p50 (router, #53 benchmark) | none published | Opensky 266 ms scroll (no model), tony-sha/opendive 359 ms |
| General request, speech end → first action | 0.98 s p50 (Roy's demo 12-21 13:24–13:36, n=17); 1.05 s (#53 benchmark) | none published | Freefall 1.23 s typing / 1.68 s click from talk-key release; Opensky 1.16–1.31 s (clock stops before the click); opendive (Gemini Live) 1.24 s |
| Transport | WebRTC via LiveKit (audio, screen video, RPC) | WebRTC (H.264 + Opus, SCTP data channel) | ~20 READMEs read: WebSocket or HTTP; none on LiveKit or Pipecat |

Roy's demo 12-21 13:24–13:36 (out/agent/skydive.jsonl): 176 actions sent, 166 ran (94%), 5 errors, 4 stopped by him, 1 held for a yes.
Holo: frame → answer p50 200 ms (n=118); 2048 key presses every 0.29 s (3.4/s). Flash with a screenshot: decision p50 1.6 s (n=247).
Found: 105 of 248 final transcripts came twice (one mic track in the room; duplication is inside the agent).

Sources: https://x.com/alexmichael/status/2132558961962353040, https://kimigao.com/blog/openai-skydive-internals/,
https://github.com/walidboulanouar/freefall, https://github.com/saadkamal/opensky, https://github.com/BOT-HARI-01/opendive,
https://openskydive.ai/how-it-works/, https://github.com/manuelpaulo/awesome-skydive-alternatives
