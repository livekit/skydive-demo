# Review of PROPOSAL.md (round 2) by Claude

Time left: build by 16:30 UTC, then an A/B against gpt-r1, merge and report by 18:45. So only the general,
cheap items are built now; the rest go into the report as next steps.

Approved, build in this order, one commit each with its test:
1. Item 1, narrowed: an autocomplete field where the spoken name matches more than one shown option is resolved
   against the refreshed options; ask only when it is truly ambiguous (two or more matches for the same name).
   A single clear match is picked without asking (Roy: speed first, no needless questions). Never type text the
   user did not give into a recipient field.
2. Item 2, narrowed: an instant navigation command (back, forward) runs only when the completed turn is exactly
   that command, never on a fragment that is part of a longer turn. No new edit-history heuristics.
3. Item 6, first half only: Flash asks for a value the user did not give instead of inventing one. One added line;
   no other prompt changes.

Mine, live: item 3 (SKY_EARLY_CLICK observation then A/B) and item 5 (S0 with cc1ddda) are checked in the
round-1 A/B and a follow-up S8b run.

Deferred to the report: 4 (closing the managed browser tab), 6b (focus traversal), 7 (drawing relationships), 8
(body preservation and styling), 9 (S5 outcome checks), 10 (4B shortcuts; agree, no eligible traffic).

Stop building by 16:30 UTC; write and commit ROUND2.md. Same rules as before; do not run live scenes or restart
anything.
