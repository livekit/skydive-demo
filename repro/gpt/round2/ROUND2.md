# Round 2: check what the speaker meant before acting

Sky now stops before accepting a suggested name, waits for a complete history command and asks for a missing field value. The browser and transcript tests passed. Whether Flash makes the right choice on a live screen still needs the matched comparison with `gpt-r1`.

## What changed

`bd3f282` · Autocomplete no longer accepts the first suggestion through a batched Enter. The browser exposes visible option names, and Flash checks the refreshed options. It should pick a sole match immediately, ask only when several match the spoken name and interpret the reply against the current list. The choice is a Flash instruction, not a hard-coded name matcher.

The text controller flags typed values absent from recent user speech, including executor actions. Both backends refuse those values when the focused field is labeled as a recipient. This depends on the field label and the available transcript. The guard uses the last 30 seconds of user entries in the timeline and recognizes spoken email addresses.

The first suite run caught a search box losing Enter. The browser now uses its existing search classification to let queries run. Headless tests exercise duplicate names, a direct click by refreshed ID, a refused invented recipient and ordinary search.

`e46db7a` · Instant back and forward require the whole spoken turn to match. This includes words already consumed by the key router. Navigation waits for a final transcript and the end-of-turn signal, or the existing quiet interval when detection is off. Tests cover fragments on either side, a stopped objection, a routed prefix and both arrival orders for the final and the end signal.

`e5fd0ad` · Flash gets one added rule to ask for a required value before attempting an edit. Tests check the instruction with and without the executor on browser and desktop. Live evaluation should check attempted values as well as committed ones.

## Offline verification

The full suite passed with 1,193 tests passing. Pytest skipped 2 tests.

```
/Users/roy/Desktop/livekit/skydive-demo/.venv/bin/python -m pytest -q -p no:cacheprovider
```

Compared with `44c6fa9`, all original Flash lines remain in order in every prompt variant. Each adds 2 lines. Image mode and JPEG settings match the baseline. The approval gate remains in place. No live scenes were run.

## Follow-up

For the matched comparison, check the actual recipient after reordered suggestions and a quick reply. Verify no send before approval. For corrections, compare the URL and subsequent responses with a standalone history command as the control. For missing values, check that the question precedes any typing.

Early-click timing and caption edits remain with the separate live evaluation. Deferred work covers deliberate managed-tab closure, focus traversal and commit verification, drawing relationships, preserving draft content and styling, and checking outcomes before conditional actions. Direct domain and named-click shortcuts need evidence of eligible traffic first.
