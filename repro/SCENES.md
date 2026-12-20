# OpenAI Skydive launch (2026-12-14), scene by scene

Source: the livestream https://www.youtube.com/watch?v=suIHOhNhgao (23:13), its auto captions (read in the built-in browser on 12-20) and stills in `openai_frames/` (file name = video time). Quotes are the presenters' commands, cut short. Links jump to the moment: append `&t=<seconds>s`.

## What Skydive looks like in the video
- A small pill under the notch: the Skydive icon, "Listening", and while it works the task in a few words ("Play 2048", "Play 2048 autonomously", "Find the man in sunglasses").
- Sky answers in text on the screen, not by voice: a dark pill below the status ("Yes, I can hear you"), and questions in large text near the work ("Who is it to, and what should it say?", "Which Andrew? Several contacts match", "Saturation is 114.4. What value?").
- It draws on the screen over any app: text, sketches, check marks (S6).
- Always listening after one click; no push-to-talk. It starts acting while the user is still talking.
- Sending waits for a spoken yes. Mouse input overrides it. Esc twice stops.

## Scenes

| # | Video time | App | What the user says (short) | What Skydive does | Ours |
|---|---|---|---|---|---|
| S0 | 02:04-02:25 (t=124) | desktop | click to start; "can you hear me?"; "write that in red"; "make it way bigger"; "get rid of that" | text answer on screen, turns red, grows, disappears, each within ~1 s | overlay caption, restyled and cleared on request |
| S1 | 02:34-03:11 (t=154) | Chrome, play2048.co | "go to 2048 and follow my instructions, press new game"; then 11 single words "Left. Down. Left. Up..." in ~9 s; "play the game yourself", "go faster", "as fast as you possibly can"; "close the window" | each arrow lands as said; then plays by itself, speeding up (score 244 in ~10 s); closes the window | same site in the harness's Chrome for Testing |
| S2 | 03:25-04:41 (t=205) | Chrome, Gmail (demo account) | "go to Gmail and draft a new email"; "write it to Andrew"; asked "Which Andrew?" → "the first one"; subject and dictated body; "a colon and a haiku about the product", "use the word skydive"; "underline every Skydive"; a second person: "need another Skydive underline"; "comic sans, big"; "each paragraph its own font and size"; "sign it Ari, Luke, and Ryan, Oxford comma"; "press send" → waits → "go ahead and send it" | composes, asks on screen, formats rich text, holds send until the yes | local Gmail-like page (no real mail) |
| S3 | 04:44-06:18 (t=284) | Chrome, excalidraw.com | "close this and open Excalidraw, draw what we talk about live"; Ryan explains the system for ~80 s to the audience; "stop drawing" | draws boxes, arrows and text of Ryan's talk as he speaks (Speed / Audio / Video understanding; Model / Network / Client; "any one slow → entire system slows") | excalidraw.com, two voices |
| S4 | 06:18-07:05 (t=378) | Finder, QuickTime Player | "close Excalidraw, go into Videos on the desktop, open the DevDay demo, maximize it, find the spot where a guy is close up on stage with sunglasses"; keeps talking meanwhile; "pause it when he's on stage" | opens the file, scrubs, misses once, finds and pauses on the man in sunglasses | a scratch video made here with a sunglasses moment |
| S5 | 07:05-07:43 (t=425) | Photo Booth (webcam) | "open Photo Booth; label Luke and Ryan above their heads; a score of zero; if Luke wins take a photo without a countdown; draw the winning move" | name labels over heads, live score, photo on Luke's win | needs a webcam and two players: stand-in page with players' hands |
| S6 | 07:50-10:59 (t=470) | Adobe Illustrator | "open Illustrator, new square document, zoom in, hide the UI"; "draw a school clock", "add the numbers faster", "hour and minute hands at the current time"; "show me ideas for a Swiss railway clock"; "implement them and check them off"; "save"; "minute ticks, refine hands"; "move the second hand" (live time) | builds the clock with Illustrator's tools, sketches ideas beside it, ticks them off, keeps the second hand moving | no Illustrator here: Freeform or Excalidraw |
| S7 | 12:30-16:46 (t=750) | Adobe Premiere Pro (pre-recorded film, Steve Way) | "open Premiere"; "playhead at 15 minutes 50 seconds"; "cut there"; "move it to a new sequence"; "zoom in on Danny", "10 more"; "play with the saturation" → asked "Saturation is 114.4. What value?" → "130"; "exposure at one"; "no, go back"; "raise Steve's audio by two"; "export it, title it I love me"; "open that clip", "play it" | every edit by voice, a question for the missing value, undo | no Premiere here: local Premiere-like editor page |
| S8 | 21:17-21:46 (t=1277) | synthetic | (talk) moving-target test: over 300 clicks a minute on Fastest, 26x Terra; Default 17x; OSWorld ~2 min per task | numbers only | our T7 page on the desktop: clicks a minute, paint → click |

Not demos: 00:00 Sam Altman intro (recorded), 11:03 Ryan on accessibility, 17:01 Tomer on safety (probe on activations + a second reasoning stage; waits on flagged actions such as payments), 19:44 privacy (video and audio not kept), 22:01 availability.
