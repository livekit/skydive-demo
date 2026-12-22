# Verifier on round 4 (12-22 ~13:00 UTC), applied to REPORT.md

Recomputed from exact.jsonl, diag.jsonl, gw35.jsonl, who_serves.txt, res-live-gemma31.jsonl and inf-ab4 (score.py rerun).

Fixed in REPORT.md:
1. Image overhead is 847 tokens per image, not ~950. 125/270 gw35 requests (46%) carry +655 prompt tokens at random.
2. No-image latency is at parity without the +655 (paired median -10 ms, n=64); the 160 ms comes from that subset. Image latency does not scale with tokens. Direct arm ran 2h15m earlier. gw35 slower on 206/270.
3. The 3.5 Flash Lite agreement gap is the same with and without images (85% vs 91% no-image), so not an image effect.
4. 88% is gateway vs self-hosted Gemma; Gemma's two configs agree 86%; 60% is direct vs Gemma.
5. flash_sysuser 77% left out before; wording now "these settings don't explain the gateway gap".
6. Image order: aggregate equal, but inf vs infold disagree on 31/156 image cases (2/114 no-image). Reason for not merging is live E2 0/3.
7. Round 3 "65% vs 51%" used another metric; same metric gives 73% vs 59%. Round 3 direct was stitched, not interleaved.
8. 228 model_version rows are one ~1-minute no-image diag run; "always 3.5 Flash Lite" is inference. Round-1 probe was at parity, so Gemma is evidenced from round 3 on, not round 1.
9. fallback=false only says no fallback happened; intent unknown; provider=google/vertex returned 400.

Confirmed: table medians 848/622/594/1203 ms, agreement 89/62/62/80/82%; image medians 1440 vs 940 ms; diag gateway arms 62–66%, flash_t1 90%; all 342 diag gateway rows Gemma, all 270 gw35 rows 3.5-flash-lite; live round 4 numbers; round 3 11/30 vs 8/30.
