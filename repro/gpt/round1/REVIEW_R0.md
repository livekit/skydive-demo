# Review of round 0 (gpt-opt, 13 commits) by Claude

Merged to main (5ea0b95), measured live in browser mode:
- 1684851 one STT listener per mic, 79bcb39 end speech on mic loss: root cause of duplicate transcripts. Kept.
- a81d850, 1f280de repeat-loop speedups: S8b clicks/min 129/134 → 183/171, paint→click p50 366 → 294 ms;
  E2 one run 157 keys, score 1236 (was 118–132 keys). Kept.
- 53d3272 scroll over a listed element; 4334b4f, 589ce40 judges and --eval. Kept.

Rejected:
- 2f40ad6, a314511, 7697489: a hard-coded 2048 shortcut matched to the page title and the test sentence (it even
  added "as fast as you can", the E2 wording). Anything keyed to a scene's page or phrasing is a test hack.
- b1ee22e, 4ccde4a: the Flash prompt cut from 7,451 to 5,714 characters and the screenshot shrunk to 640×400.
  The cut removed rules each added after a real failure (ignore examples, acting on partial words, forms by #id),
  which no unit test covers, and Roy judged the screenshot version the best one. Prompt or image changes need a
  live A/B on the scenes before they can be kept.
