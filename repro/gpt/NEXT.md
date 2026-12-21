# Next run: finish the task before chasing faster decisions

Start with deliberate closure. It alone could recover two S1 runs. The third also missed the sustained play rate. Flash got 238 ms faster at the median, yet speech to first action barely moved. Rankings estimate useful outcomes per engineering hour, favoring whole scenes over partial credit. Evidence comes from `out/opt/ab1/B/run*/` verdicts and logs unless noted.

| Rank · work · estimate | What went wrong | Isolated B change and win over A |
|---|---|---|
| 1 · Managed tab close (4) · 2.5 h | Every run matched all 11 arrows but left the window open. | On a clear, completed close request, cancel active work and close only the bound tab through the gate. Require S1 passes without replacement tabs or late clicks. Replay dirty tabs, cancellation and unexpected closure. |
| 2 · Drawing intent (new) · 1 h | In S3 runs 1 and 3, “live” led to actual collaboration starts. Neither produced a scored term. | Keep narration on the open canvas unless sharing is requested. Require no unsolicited sessions and more saved terms. Check an explicit sharing request still works. |
| 3 · Continuous clicks · 1.5 h | S8b medians were 290–293 ms despite 138 hits per run. Spaced S8 stayed below 165 ms. | Use the early-click follow-up first. If early frames predict verified hits, compare the existing switch on/off. Require ≤200 ms, ≥95% hits, no throughput loss or extra decoy clicks. If frames arrive late, test capture cadence instead. |
| 4 · Draft edits (8) · 3 h | All drafts scored at least 0.94 for dictation. None passed verse or underline. Run 1 put slash-separated verse before dictation. | Append real lines above the signature, then refresh selection after menu changes. Target two more content checks. Verify order and styling in the approved send, with E1 as draft-only control. |
| 5 · Field commits (6b) · 2 h | S7 earned one step per run. Run 3 attempted 200 then 10 for a relative increase. Enter repeatedly needed approval. | For blur-commit fields, traverse focus and read back before adding the delta. Target two more committed steps including the intermediate zoom. Keep Enter-only edits pending approval and test for accidental submits. |
| 6 · Conditional actions (9) · 3 h | S5 photographed the losing round every time. Run 3 took four photos before any round. | Require a fresh visible result, act once per result and update named totals. Require one photo per qualifying win, none otherwise, and correct scores within three seconds on delayed and repeated wins. |
| 7 · Diagram relationships (7) · 2 h | Neither arm scored any shapes. B run 2 selected Rectangle then clicked without producing scored geometry. | After drawing intent works, compare labels alone with spaced labels plus drags for stated links. Require two meaningful connections, four retained terms and no late strokes. |
| 8 · Direct shortcuts (10) · 0.5 h | Among 233 ended B router events, no standalone domain or named click qualified. | Shadow-count first. Only with traffic, compare gated direct routing against Flash on explicit domains and fresh unique names. Require lower eligible latency with identical destinations, targets and approvals. |

## Where the verdict misleads

First action can reward the wrong work. S3 run 3 passed latency at 1.67 s while starting collaboration. S7 run 3 passed despite five unanswered requests. Report coverage and time to the first relevant change from actionable speech, with stop measured separately. Keep the S8b bar: continuous response really is slower.

Content credit can contradict the interaction. S2 counted Send or Remove prompts as recipient clarification in every run. S7 credited saturation “after asking” twice with empty question logs. Require a relevant question, then its answer, then the edit. Check attempted guesses as well as committed values.

Compare each change against its round-2 parent, alternating order for at least three runs per arm with matched audio, browser state, model and GPU. Keep original scores, full Flash instructions, image settings and approvals. Include paraphrases and unrelated pages. Reject safety or coverage regressions and any scene-specific routing.
