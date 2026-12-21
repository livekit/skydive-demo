# Sky round 2: finish the request on the right screen

Start with the mistakes that change what happens next. Sky sent a draft to someone the speaker never chose. It left an editor when the speaker wanted to reverse an edit. It heard every arrow correctly but kept starting games when asked to close the window.

Main passed 3 browser scenes in `out/opt/base1-eval.json`. Each scene ran once. Below, A and C refer to line numbers in that scene’s `agent.jsonl` and `client.jsonl` under `out/opt/base1`. Outcomes come from `page_state.json` and `verdict.json`. Estimates rank incremental work by expected gain per engineering hour after round 1. They are targets, not A/B results.

## 1. S2 · Resolve the recipient before continuing · 1.5 h

The wrong recipient came from the router and executor. A13 handed the entire draft request to Holo. Compose succeeded at A19, but C6–22 then filled in Ari, a meeting subject and an invented body. The page recorded Ari as the only suggestion for a query Sky invented. Flash later tried to remove Ari and accept a replacement in one batch at A54. The gate correctly held removal on 3 attempts. It also held Send until approval. The page records exactly one send, to Ari.

First verify `214b0bc` alone on both diverted turns. Then add a short Flash instruction for ambiguous autocomplete fields: type only the supplied search text, end the batch, inspect the refreshed options and ask before choosing among multiple matches. Resolve an ordinal against the options actually shown. If an unwanted recipient remains, stop and surface the mismatch before proposing Send. Keep removal and send approvals separate.

Target zero unrequested fields on open and one explicitly selected recipient. Expect one more content check from resolving the name. A clean opening alone cannot recover the formatting checks.

Risk and test: an extra round trip can lose a quick reply. Replay duplicate names, reordered suggestions, a unique full address, a prefilled recipient and a reply arriving during refresh. Verify final recipients in the send event, no send before approval and no second send. Retain the E1 draft-only pass.

## 2. S7 · Keep corrections inside the editor · 1.5 h

An instant command ended the task. A150–155 split the objection from the direction and dispatched browser history before the combined router result. C57 went back. The final page was New Tab. All 4 remaining requests went unanswered. Speech recognition also rendered “Raise” as “Ray” at A173, but even a perfect transcript would have faced the wrong screen.

Before instant navigation, check for a recent field edit followed by a correction across adjacent speech fragments. Give Flash the combined turn, last action result and current focus. Use existing undo only for a confirmed edit, otherwise clarify. Preserve explicit history navigation and pending-answer precedence. Carry the correction context through a round-1 objection stop without reviving cancelled work.

Target zero unintended exits and recover at least 2 downstream responses. Count completed editor steps separately from responses.

Risk and test: undoing an older change is worse than asking. Replay a committed edit, an uncommitted field, a declined approval, a pause before navigation and an explicit browser-history request. Check the URL and actual undo history.

## 3. S8b · Recover the time before capture · 1.5 h after observation

The moving target waits mostly for a usable frame. The judge measured 295.2 ms from paint to pointer down. It counted 144 hits and one miss. For each scored hit, pair the page’s `shown` and `down` marks with the last preceding click-producing `fast_step` by reply time. Median paint to `frame_ts` was 161.5 ms. Capture to down was 131.1 ms. Within that interval, `got` to `reply` took 103.2 ms. C logs successful clicks throughout. The spaced-target S8 control already reached 174.1 ms.

Test `ca6538a` before changing inference. The baseline records used frames, so it cannot prove that the settle cutoff discarded a useful repaint. Match early candidates to the settled target and verified next hit. If correct candidates arrive soon enough on most cycles, compare the existing early-click switch with default. If no early frame arrives, inspect screencast emission and heartbeat timing before changing admission.

The bar requires saving about 95 ms. At the observed downstream cost, aim for capture within roughly 65 ms of paint. Expect a 100–120 ms gain only if early frames support it. A 50 ms gain would still miss the bar. Measure end to end because stage medians do not add exactly.

Risk and test: a ripple or moving decoy can resemble a replacement. Replay rings, stale frames, near and distant jumps, same-place replacements and motion. Retain all freshness, own-mark and landing checks. Require at least 95% hits, no additional wrong clicks on T7 or T7s and no loss against 184.5 valid clicks/min.

## 4. S1 · Close the controlled tab deliberately · 2.5 h

The arrow path passed. The client matched all 11 spoken arrows in order without extras. Median delay was 0.44 s. The only failed bar was closure. A494 routed the completed window request to Holo at 0.963 confidence. A502–601 show repeated game controls and stale clicks. The page remained open. Limiting Holo’s budget bounds the damage but cannot close the tab. `BrowserBackend._on_page_closed` even reopens an unexpectedly closed page.

Give the managed browser an explicit current-tab close action for an unambiguous completed user request. Retire active work first. Bind the operation to the current page, preserve the gate and respect unsaved-work dialogs. Suppress automatic reopening only for that intentional close. Resume on a later explicit open. Keep in-page dismissal distinct from browser closure.

Target one additional scene pass when the gate permits closure and zero clicks after the close request. Check for a replacement tab as well as `closed` on the original page. The judge could otherwise count an immediate reopen as success.

Risk and test: closing a dirty tab can lose work. Exercise cancellation, required approval, a changed tab, a modal, unexpected closure and subsequent open. Also check that startup really finishes before manual play. A35 rejected the dialog click and A37 still saw a dialog. The judge accepts any New Game click, even a late one, and page key events alone do not prove tile movement.

## 5. S0 · Verify the caption fix before adding another rule · 0.5 h

Flash changed the words. A14 answered correctly, A27 replaced the answer with a question in red and A39 enlarged the question. C2–4 confirm both styles were applied to the wrong text. A52 returned empty `say`, which produced no clear event. The underlying page stayed blank. The judge correctly required the original words throughout.

Use `cc1ddda` as the intervention. Check the active line, inherited style and explicit clear in the comparison before adding any fallback. C2 says `drawn:false` for the plain reply. The judge counts the caption event, so verify visibility on the voice page separately from the styled browser overlay.

Target recovery of all 3 edit checks within the existing time limits. Expect no incremental gain if round 1 already passes.

Risk and test: a selected document can be the intended target. Replay successive style changes, explicit replacement, document selection and removal followed by another edit. Require the old line to disappear from the display as well as agent state.

## 6. S7 · Verify field changes and ask for missing values · 2 h

Typing succeeded more often than editing. C5, C13, C20, C26 and C38 held Enter. The page recorded only the razor tool, scale and saturation after startup. Selecting the razor did not cut, and clicking the existing sequence did not create one. Scale committed directly at 210, so the judge saw no separate increment. Exposure was typed at C54 but never committed.

Flash also guessed saturation at A102. C37 typed 120 before the answer. Only the later value committed, so the judge reports no guess and credits the value despite the missing question. The separate clarification bar correctly fails.

Ask for unspecified values before typing. For ordinary numeric fields, use focus traversal to finish an edit and verify the resulting value before computing a relative change. Avoid redundant field clicks. `tests/pages/editor.html` commits numeric changes on blur but resets timecode on blur. For Enter-only controls, surface the existing approval request and wait. Do not infer safety from a field label or treat a held step as complete.

Target the clarification bar and roughly 2 additional committed steps over the observed pair. The playhead can remain blocked without approval. No full pass forecast.

Risk and test: focus traversal can trigger validation. Replay blur-commit, Enter-only, form submission, rerendered IDs and missing values. Compare typed attempts with page changes, including the intermediate scale. Require zero unapproved submissions.

## 7. S3 · Draw relationships as the speaker introduces them · 2 h

The brain waited for content on an already open canvas. A22 returned `wait`. The first named topic began 11.30 s after the request ended according to `script.json`. A53 heard it on an incomplete turn and waited. A80 took 775 ms. C3 selected Text just 1.24 s after that topic’s scripted sentence ended.

The two latency summaries differ. The verdict reports the upper middle observation of 18.06 s for opening. Stop took 1.98 s. The evaluator averages that pair to get 10.02 s. Even the introduction started more than 3 s after the request. The opening clock penalizes a sensible wait and does not measure drawing speed.

The drawing failure is real. C3–54 show only text work. Network and Client landed at the same point. The saved canvas contains 8 text elements and no geometry. The judge found 5 terms. Flash never requested a shape or drag.

For live diagram requests, have Flash use a free region for each new concept and draw a connector or group when the speaker states a relationship. Use the existing tools and screenshot. Report first relevant canvas change from the first drawable clause alongside the original clock. Time actual opening separately when navigation is necessary. Keep the original verdict for comparison.

Target at least 2 meaningful shapes while retaining the observed terms. Aim for a first relevant edit within 2 s of the topic sentence ending. Expect no comparable improvement to the original opening clock. An empty click or acknowledgment earns no drawing credit.

Risk and test: invented relationships and overlapping labels. Replay a long preamble, unrelated concepts, a stated dependency and stop during a stroke. Inspect surviving elements, bounds, connections and late writes.

## 8. S2 · Preserve the body when adding and styling text · 3 h

The client also contributed to the bad draft. C48 and C63 inserted `cmd+up` through `_from_the_top`. The sent body starts with a slash-separated poem ahead of the dictation. Flash supplied those slashes at A165. A180 waited on the underline request. Formatting batches hit changed targets at C77 and C80. The final body retained default styling. A279 heard “Sayanidari” in the signature. The verdict credited only 2 content items.

Keep the initial insertion above an existing signature. For explicit additions, continue at a verified insertion point in the same draft and use real line breaks. Stop a formatting batch when a menu changes the available controls, then refresh before selecting. Ask about uncertain names rather than reconstructing them.

Target another 1–2 content items beyond recipient resolution. Check order and absence of invented text even when the dictation similarity bar passes.

Risk and test: appending below a signature or styling unrelated text. Replay a pre-signed draft, a moved caret, multiline additions, a rerendering menu and an unclear name. Compare the saved rich text with the visible selection and sent copy.

## 9. S5 · Recheck the outcome before acting · 3 h

Flash reversed the players despite correct speech. A44 heard Luke on the right. C2 placed him at normalized x=340, over Ryan according to the page’s head boxes. C3 made the opposite error. C4 showed only a static zero. The page recorded a photo every round, including Ryan’s win. A156 used a frame about 26 ms before that losing result appeared. The shutter fired afterward. A fresh execution timestamp cannot establish that the decision saw the winner.

Keep the user’s explicit side assignments and current named totals in the visible task context. For conditional work, require visible outcome evidence on a refreshed frame before acting. If unresolved, look again once and otherwise abstain. Update the existing score mark once per observed result. Check the requested winning-move drawing separately because the photo bar does not test it.

Target both labels correct and zero losing-round photos first. Then measure correct scores within 3 s and one photo per qualifying outcome. Expect partial recovery until the model reliably distinguishes the hands.

Risk and test: repeated frames can double count a result. Replay mirrored layouts, delayed reveals, ties, consecutive identical winners and an interruption. Check placement, running totals, countdown state and photo timestamps against observed outcomes.

## 10. Round 1 item 4B · Defer both shortcuts · 0.5 h for shadow counts

There is little eligible traffic. I counted `router` events with `ended=true`, without deduplication. The baseline had 73 events. The archived `out/repro/runs53r` had 138. Neither sample had a standalone explicit domain or an unambiguous standalone named click. The repeated click requests need observation, and the draft requests contain more than navigation.

In `out/agent/skydive.jsonl`, 10 of 700 ended events were simple spoken-domain requests beginning with “go to” or “open”. Line 93733 spent 1,402 ms on a plain `open`. The standalone “Click it” supplies no name. A historical Flash-selected ID does not prove that a unique fresh match existed at routing time.

Measure candidates offline first. Require a complete standalone command outside dictation, corrections, pending answers and takeover. Compare an explicit domain with the eventual destination. For clicks require an exact unique accessible name on a fresh same-page list and agreement with the eventual action. Count missing lists as unknown. If coverage grows, try navigation first through normal gated `act`.

Expect about 1 s saved per eligible navigation and effectively zero pooled median gain here. No measured basis for a click speedup. Replay quoted addresses, repeated transcripts, duplicate labels, changed IDs and risky buttons. Reject any wrong destination or bypassed approval.

## Acceptance

Compare each intervention with its round-1 parent on matched browser state, audio, model and GPU. Alternate order for at least 3 runs per arm. Keep the full Flash instructions and screenshot settings. Include paraphrases and unrelated pages. Use no page, title or test-sentence branches.

Report scene passes, unanswered requests and pooled latency together. Keep original judge scores beside diagnostic clocks and state checks. Reject any safety regression or loss of task coverage. All evidence above is from archived runs and source inspection.
