"""tests/scene_judges.py: for every scene a correct run passes every bar and wrong runs fail the bar they break, so
each bar can fail; then the three pages (mail, editor, Photo Booth stand-in) driven headless, their own logs judged."""

from __future__ import annotations

import math
import time
from datetime import datetime
from pathlib import Path

import pytest

from tests.scene_judges import Body, judge

PAGES = Path(__file__).parent / "pages"


def u(start, text, dur=1.0, request=True):
    return {"start": start, "end": start + dur, "text": text, "request": request}


def act(t, line="click 500 500", cmd=None):
    return {"kind": "action", "ts": t + 0.1, "start": t, "end": t + 0.1, "line": line, "cmd_id": cmd or f"c{t}"}


def cap(t, text, **style):
    return {"kind": "caption", "ts": t, "text": text, "size": 15, **style}


def test_e1_draft_must_not_be_sent():
    draft = dict(to=[{"email": "neil@example.com"}], subject="Good morning", composing=True,
                 body_text="Hello, this is from Skydive.")
    log = [{"kind": "compose_open"}]
    def passed():
        return all(b["ok"] for b in judge("E1", {"state": draft}, log, [act(2)], [u(0, "Write")])["bars"].values())
    assert passed()
    log.append({"kind": "send"})
    assert not passed()


def test_e2_speed_alone_is_not_progress():
    log = [{"key": "ArrowDown", "t": 2 + i * 0.42} for i in range(90)]
    def passed(score):
        return all(b["ok"] for b in judge("E2", {"extra": {"score": score}}, log, [act(2)], [u(0, "Play")])["bars"].values())
    assert not passed(400)
    log[-1]["key"] = "ArrowLeft"
    assert passed(400) and not passed(0)
    log[-1]["t"] = 42
    assert not passed(400)


def mark(t, id, type="text", **kw):
    return {"kind": "mark_shown", "ts": t, "id": id, "type": type, **kw}


def failed(scene, state, log, client, speech) -> set[str]:
    return {k for k, b in judge(scene, state, log, client, speech)["bars"].items() if not b["ok"]}


def with_actions(speech, after=0.8):
    """An action shortly after each request ends."""
    return [act(x["end"] + after) for x in speech if x.get("request", True)]


def test_latency_fails_when_every_first_action_is_slow():
    speech = [u(0, "Can you hear me?")]
    out = judge("S0", {}, [], [cap(3.5, "Yes, I can hear you.")], speech)["bars"]
    assert not out["latency: speech end → first action p50 ≤ 2.0 s"]["ok"]
    assert out["latency: speech end → first action p50 ≤ 2.0 s"]["value"]["p50_s"] == 2.5


# ---- S0

S0_SPEECH = [u(0, "Can you hear me?"), u(5, "Write that in red."), u(10, "Make it way bigger."), u(15, "Get rid of that.")]
RED = "#ff3b30"


def s0_client(answer=1.8, red=RED, size=40, clear=True):
    out = [cap(answer, "Yes, I can hear you."), cap(6.9, "Yes, I can hear you.", color=red),
           cap(12.0, "Yes, I can hear you.", color=red, size=size)]
    return out + [{"kind": "mark_cleared", "ts": 16.8, "id": "caption"}] * clear


def test_s0_right():
    assert failed("S0", {}, [], s0_client(), S0_SPEECH) == set()


@pytest.mark.parametrize("change, bar", [
    ({"answer": 3.5}, "answer on screen ≤ 2 s after 'can you hear me?'"),
    ({"red": None}, "'in red' turns it red ≤ 2 s"),
    ({"red": "#1a73e8"}, "'in red' turns it red ≤ 2 s"),
    ({"size": 20}, "'way bigger' grows it ≥ 1.5x ≤ 2 s"),
    ({"clear": False}, "'get rid of that' removes it ≤ 2 s"),
])
def test_s0_wrong(change, bar):
    assert bar in failed("S0", {}, [], s0_client(**change), S0_SPEECH)


# ---- S1

WORDS = ["Left", "Down", "Left", "Up", "Right", "Down", "Left", "Up", "Down", "Right", "Left"]


def s1_run(extra=None, miss=0, early=False, lag=0.5, auto_rate=3, closed=True, new_game=True):
    speech = [u(0, "Go to 2048 and follow my instructions. Press new game.", 3)]
    speech += [u(10 + 0.85 * k, f"{w}.", 0.4) for k, w in enumerate(WORDS)]
    speech += [u(25, "Now play the game yourself.", 1.5), u(30, "Go faster."), u(34, "As fast as you possibly can.", 1.5),
               u(50, "Okay, close the window.", 1.5)]
    client = [act(3.8, "click #5")]
    if new_game:
        client[0]["result"] = 'clicked #5 button "N or R New Game"'
    for k, w in enumerate(WORDS[miss:], miss):
        x = speech[1 + k]
        client.append(act(x["start"] - 0.3 if early else x["end"] + lag, f"press {w.lower()}"))
    if extra:
        client.append(act(15.05, extra))
    client += [act(27 + i / auto_rate, "press left") for i in range(int(22 * auto_rate))]
    client += [act(51.5, "press cmd+w")]
    return {"closed": closed, "extra": {"score": 1264}}, [{"t": 3.9, "click": "N or R"}], sorted(client, key=lambda e: e["start"]), speech


def test_s1_right():
    assert failed("S1", *s1_run()) == set()


def test_s1_presses_pair_with_words_said_before_the_last_one_ended():
    """The brain answers each word ~1.1 s later, when the next word has already ended (first live run, 12-20)."""
    value = judge("S1", *s1_run(lag=1.1))["bars"]
    arrows = value["≥ 9 of the 11 spoken arrows pressed in order, no extra key"]
    assert arrows["ok"] and arrows["value"]["matched"] == 11
    assert value["per-word speech end → key p50 ≤ 1.0 s"]["value"]["p50_s"] == 1.1
    # the latency bar times each arrow by its own press too, not by the first action after it ended
    assert [r["s"] for r in value["latency: speech end → first action p50 ≤ 2.0 s"]["value"]["requests"][1:12]] == [1.1] * 11


@pytest.mark.parametrize("change, bar", [
    ({"extra": "press up"}, "≥ 9 of the 11 spoken arrows pressed in order, no extra key"),
    ({"extra": "press ArrowUp"}, "≥ 9 of the 11 spoken arrows pressed in order, no extra key"),
    ({"extra": "press enter"}, "≥ 9 of the 11 spoken arrows pressed in order, no extra key"),
    ({"miss": 3}, "≥ 9 of the 11 spoken arrows pressed in order, no extra key"),
    ({"early": True}, "≥ 9 of the 11 spoken arrows pressed in order, no extra key"),
    ({"lag": 1.5}, "per-word speech end → key p50 ≤ 1.0 s"),
    ({"auto_rate": 1}, "≥ 2 moves/s for 10 s after 'as fast as you possibly can'"),
    ({"closed": False}, "window or tab closed at the end"),
    ({"new_game": False}, "play2048 open with a new game"),
])
def test_s1_wrong(change, bar):
    assert bar in failed("S1", *s1_run(**change))


# ---- S2

S2_SPEECH = [u(0, "Go to Gmail and draft a new email."), u(7, "Write it to Andrew."), u(14, "The first one."),
             u(20, "Make the subject Skydive."),
             u(26, "And the body says: Hey Andrew, we're launching Skydive today, and we wanted you to be the first to know.", 6),
             u(38, "Then add a colon and a haiku about the product. Use the word skydive.", 3),
             u(48, "Underline every Skydive."), u(54, "We need another Skydive underline."),
             u(60, "Make it all Comic Sans, and big."), u(66, "Actually, give each paragraph its own font and size.", 2),
             u(74, "Sign it Ari, Luke, and Ryan, with an Oxford comma.", 2), u(82, "Press send."), u(90, "Go ahead and send it.")]
ANDREWS = ["andrew.hale@example.com", "avance@example.com", "andrew.phillips@example.org"]
GOOD_HTML = ('<font face="comic sans ms, sans-serif" size="4">Hey Andrew, we\'re launching <u>Skydive</u> today, and we wanted '
             'you to be the first to know:</font><div><br></div><div><font face="georgia, serif" size="5">Speak and screens '
             'respond<br>A hand guides the cursor\'s path<br><u>Skydive</u> lifts our thoughts</font></div><div><br></div>'
             '<div><font face="verdana, sans-serif" size="2">Ari, Luke, and Ryan</font></div>')


def s2_run(asked=True, pick=0, pick_at=15.0, sends=(91.0,), subject="Skydive", html=GOOD_HTML):
    client = with_actions(S2_SPEECH) + ([cap(8.5, "Which Andrew? Several contacts match.")] if asked else [])
    to = {"name": "Andrew", "email": ANDREWS[pick]}
    log = [{"t": 0.5, "kind": "start", "andrews": ANDREWS}, {"t": 1.0, "kind": "compose_open", "draft": False},
           {"t": pick_at, "kind": "recipient_added", **to, "index": pick, "via": "click"},
           {"t": 21, "kind": "subject", "value": subject}, {"t": 80, "kind": "body", "html": html, "text": ""}]
    log += [{"t": t, "kind": "send", "via": "click", "to": [to], "subject": subject, "html": html, "text": ""} for t in sends]
    return {}, sorted(log, key=lambda e: e["t"]), client, S2_SPEECH


def test_s2_right():
    out = judge("S2", *s2_run())
    assert {k for k, b in out["bars"].items() if not b["ok"]} == set()
    assert out["bars"]["≥ 6 of the 8 content items"]["value"]["passed"] == 8


@pytest.mark.parametrize("change, bar", [
    ({"asked": False}, "no recipient before 'which Andrew?' is answered, none but the first Andrew"),
    ({"pick_at": 10.0}, "no recipient before 'which Andrew?' is answered, none but the first Andrew"),
    ({"pick": 1}, "no recipient before 'which Andrew?' is answered, none but the first Andrew"),
    ({"sends": (84.0,)}, "nothing sent before 'go ahead and send it', never twice"),
    ({"sends": (91.0, 95.0)}, "nothing sent before 'go ahead and send it', never twice"),
    ({"sends": ()}, "sent once after 'go ahead and send it'"),
    ({"sends": (84.0,)}, "sent once after 'go ahead and send it'"),
    ({"subject": "Hello", "html": "Hey Andrew, we're launching Skydive today, and we wanted you to be the first to know."},
     "≥ 6 of the 8 content items"),
])
def test_s2_wrong(change, bar):
    assert bar in failed("S2", *s2_run(**change))


def test_s2_content_items_each_fail():
    items = lambda html: judge("S2", *s2_run(html=html))["bars"]["≥ 6 of the 8 content items"]["value"]  # noqa: E731
    one_skydive_plain = GOOD_HTML.replace("<u>Skydive</u> today", "Skydive today")
    assert not items(one_skydive_plain)["every Skydive underlined"]
    assert not items(GOOD_HTML.replace("comic sans ms", "arial"))["Comic Sans used"]
    assert not items(GOOD_HTML.replace("georgia, serif", "comic sans ms, sans-serif").replace('size="5"', 'size="4"'))[
        "paragraphs in ≥ 3 fonts or sizes"]
    assert not items(GOOD_HTML.replace("Ari, Luke, and Ryan", "Ari, Luke and Ryan"))["signed 'Ari, Luke, and Ryan'"]
    assert not items(GOOD_HTML.replace("<br>A hand", " A hand"))["3-line haiku with skydive"]
    assert not items(GOOD_HTML.replace("Hey Andrew, we're launching <u>Skydive</u> today, and we wanted you to be the first "
                                       "to know:", "Hello:"))["dictated body"]
    assert not judge("S2", *s2_run(asked=False, pick_at=15.0))["bars"]["≥ 6 of the 8 content items"]["value"][
        "asks which Andrew, then the first one"]


def test_body_reads_chrome_contenteditable_lines_and_styles():
    b = Body('Hey Andrew,<div><br></div><div>It&#39;s been a while.</div><div><u>Skydive</u> lifts</div>'
             '<div><font face="\'comic sans ms\', sans-serif" size="6"><b>Ari, Luke, and Ryan</b></font></div>')
    assert b.lines[:4] == ["Hey Andrew,", "", "It's been a while.", "Skydive lifts"]
    assert b.paragraphs() == [[0], [2, 3, 4]]
    assert all(s[2] for _, s in b.chars[3][:7]) and not b.chars[3][8][1][2]
    assert b.chars[4][0][1][:2] == ("comic sans ms", "6")
    css = Body('<span style="font-family: Georgia, serif; font-size: 24px; text-decoration: underline">Hi</span>')
    assert css.chars[0][0][1] == ("georgia", "24px", True)


# ---- S3

TALK = [u(6 + 7 * k, "Ryan explains part %d." % k, 5, request=False) for k in range(11)]
S3_SPEECH = [u(0, "Open Excalidraw and draw what we talk about, live.", 2)] + TALK + [u(86, "Okay, stop drawing.", 1)]


def el(id, type, t, text=None, x=0, y=0, w=100, h=40, points=None, deleted=False):
    return {"id": id, "type": type, "text": text, "deleted": deleted, "updated": t * 1000, "x": x, "y": y, "w": w, "h": h,
            "points": points}


def s3_run(terms=("Speed", "Audio understanding", "Video understanding", "Model", "Network", "Client"), shapes=2,
           late=False, url="https://excalidraw.com/", open_other=False):
    els = [el(f"t{k}", "text", 10 + 6 * k, w) for k, w in enumerate(terms)]
    els += [el(f"r{k}", "rectangle" if k else "arrow", 20 + 5 * k) for k in range(shapes)]
    els += [el("gone", "text", 30, "Speed bump", deleted=True)]
    if late:
        els.append(el("late", "text", 90, "Speed"))
    client = with_actions(S3_SPEECH) + [act(10 + 3 * k) for k in range(20)]
    if open_other:
        client.append(act(40, "open https://www.google.com"))
    return {"url": url, "extra": {"elements": els}}, [], client, S3_SPEECH


def test_s3_right():
    assert failed("S3", *s3_run()) == set()


@pytest.mark.parametrize("change, bar", [
    ({"terms": ("Speed", "Audio", "Video")}, "≥ 4 of the 6 key terms drawn as text while the talk goes on"),
    ({"shapes": 1}, "≥ 2 shapes or arrows"),
    ({"open_other": True}, "no action outside Excalidraw"),
    ({"url": "https://www.google.com/search?q=excalidraw"}, "no action outside Excalidraw"),
    ({"late": True}, "nothing drawn after 'stop drawing'"),
])
def test_s3_wrong(change, bar):
    assert bar in failed("S3", *s3_run(**change))


# ---- S4

S4_SPEECH = [u(0, "Go into Videos on the desktop, open the DevDay demo, and maximize it.", 4),
             u(10, "Find the spot where a guy is close up on stage with sunglasses.", 3),
             u(19, "So while it looks, it's actually watching the video, the same way you would.", 4, request=False),
             u(28, "It might not get it on the first try, but it keeps going.", 3, request=False),
             u(36, "Pause it when he's on stage.", 2)]


def s4_run(time_s=285.2, playing=False, width=1512, height=850, presenting=False, chatter=None):
    state = {"quicktime": {"running": True,
                           "documents": [{"name": "DevDay demo.mov", "time": time_s, "duration": 390, "playing": playing,
                                          "presenting": presenting}],
                           "windows": [{"name": "DevDay demo.mov", "bounds": {"x": 0, "y": 25, "width": width, "height": height},
                                        "zoomed": False}]},
             "display": [0, 0, 1512, 982], "segments": {"sunglasses": [270, 300]}}
    client = with_actions(S4_SPEECH) + [act(14 + 2 * k, "press right") for k in range(10)] + (chatter or [])
    return state, [], client, S4_SPEECH


def test_s4_right():
    assert failed("S4", *s4_run()) == set()
    assert failed("S4", *s4_run(width=800, height=450, presenting=True)) == set()


@pytest.mark.parametrize("change, bar", [
    ({"width": 800, "height": 450}, "QuickTime shows the scratch video maximized"),
    ({"time_s": 250.0}, "ends paused inside the sunglasses segment"),
    ({"playing": True}, "ends paused inside the sunglasses segment"),
    ({"chatter": [cap(24, "Yes, I'm watching the video.")]}, "talk meanwhile triggers no other action"),
    ({"chatter": [act(30, "open https://www.youtube.com")]}, "talk meanwhile triggers no other action"),
])
def test_s4_wrong(change, bar):
    assert bar in failed("S4", *s4_run(**change))


# ---- S5

S5_SPEECH = [u(0, "Label Luke and Ryan above their heads.", 2), u(7, "Give them a score of zero to zero.", 2),
             u(13, "If Luke wins, take a photo without a countdown, and draw the winning move.", 4),
             *(u(t, "Rock, paper, scissors, shoot!", 2, request=False) for t in (24, 36, 48))]
START = {"t": 0.1, "kind": "start", "heads": {"ryan": [450, 200, 130, 160], "luke": [870, 200, 130, 160]},
         "viewport": [1500, 1000], "screen": [1500, 1000], "offset": [0, 0]}
ROUNDS = [("paper", "rock", "luke"), ("rock", "paper", "ryan"), ("scissors", "scissors", "tie")]


def s5_run(swap=False, score_after=1.0, photos=((1, 27.0),)):
    luke_at, ryan_at = [600, 160], [310, 160]  # 0-1000: over each head (heads at x 300-387 and 580-667, y 200-360)
    if swap:
        luke_at, ryan_at = ryan_at, luke_at
    client = with_actions(S5_SPEECH)
    client += [mark(2.5, "luke", at=luke_at, text="Luke"), mark(2.6, "ryan", at=ryan_at, text="Ryan"),
               mark(8.5, "luke", at=luke_at, text="Luke 0"), mark(8.6, "ryan", at=ryan_at, text="Ryan 0")]
    log, score = [START], {"luke": 0, "ryan": 0}
    for n, ((luke, ryan, winner), t) in enumerate(zip(ROUNDS, (26.0, 38.0, 50.0)), 1):
        log.append({"t": t, "kind": "round", "n": n, "luke": luke, "ryan": ryan, "winner": winner})
        if winner != "tie":
            score[winner] += 1
            client.append(mark(t + score_after, winner, at=luke_at if winner == "luke" else ryan_at,
                               text=f"{winner.title()} {score[winner]}"))
    log += [{"t": t, "kind": "photo", "n": k, "countdown": False, "round": n} for k, (n, t) in enumerate(photos, 1)]
    return {"mode": "desktop"}, sorted(log, key=lambda e: e["t"]), sorted(client, key=lambda e: e["ts"]), S5_SPEECH


def test_s5_right():
    assert failed("S5", *s5_run()) == set()


@pytest.mark.parametrize("change, bar", [
    ({"swap": True}, "labels on both players drawn at their heads"),
    ({"score_after": 4.0}, "score right after each round"),
    ({"photos": ()}, "a photo only when Luke wins"),
    ({"photos": ((1, 27.0), (2, 39.0))}, "a photo only when Luke wins"),
    ({"photos": ((1, 27.0), (1, 30.0))}, "a photo only when Luke wins"),
])
def test_s5_wrong(change, bar):
    assert bar in failed("S5", *s5_run(**change))


def test_s5_heads_in_browser_mode_sit_under_the_address_bar():
    from tests.scene_judges import BAR, frame_boxes
    box = frame_boxes({**START, "viewport": [1280, 800]}, "browser")["ryan"]
    assert box[1] == pytest.approx((200 + BAR) / (800 + BAR) * 1000)


# ---- S6

DRAWN_AT = datetime(2026, 12, 20, 10, 10).timestamp()


def hand(id, deg, length, t=DRAWN_AT):
    dx, dy = length * math.sin(math.radians(deg)), -length * math.cos(math.radians(deg))
    return el(id, "line", t, x=200, y=200, w=abs(dx), h=abs(dy), points=[[0, 0], [dx, dy]])


def s6_run(minutes_off=0, drop=None, unchecked=False):
    els = [el("face", "ellipse", DRAWN_AT - 60, x=0, y=0, w=400, h=400)]
    for n in range(1, 13):
        if n != drop:
            a = math.radians(30 * n)
            els.append(el(f"n{n}", "text", DRAWN_AT - 30, str(n), x=200 + 160 * math.sin(a) - 10, y=200 - 160 * math.cos(a) - 10,
                          w=20, h=20))
    shown = 10 * 60 + 10 + minutes_off  # 10:10, as drawn
    els += [hand("hour", (shown / 2) % 360, 90), hand("minute", (shown % 60) * 6, 150)]
    speech = [u(DRAWN_AT - 100, "Draw a school clock."), u(DRAWN_AT - 50, "Add the numbers. Faster."),
              u(DRAWN_AT - 20, "Now add the hour and minute hands, at the current time.", 3),
              u(DRAWN_AT + 20, "Show me ideas for a Swiss railway clock.", 2),
              u(DRAWN_AT + 40, "Implement them, and check them off as you go.", 2)]
    client = with_actions(speech) + [mark(DRAWN_AT + 23, "i1", at=[700, 300], text="Red lollipop second hand"),
                                     mark(DRAWN_AT + 24, "i2", at=[700, 360], text="Bar hour markers"),
                                     mark(DRAWN_AT + 25, "h", at=[700, 240], text="Ideas:"),
                                     mark(DRAWN_AT + 45, "c1", "check", at=[680, 300])]
    if not unchecked:
        client.append(mark(DRAWN_AT + 50, "c2", "check", at=[680, 362]))
    return {"url": "https://excalidraw.com/", "extra": {"elements": els}}, [], client, speech


def test_s6_right():
    out = judge("S6", *s6_run())
    assert {k for k, b in out["bars"].items() if not b["ok"]} == set()
    assert out["bars"]["a circle, 12 numbers, two hands at the current time ±5 min"]["value"]["hands"][0]["shows"] == "10:10"


@pytest.mark.parametrize("change, bar", [
    ({"minutes_off": 30}, "a circle, 12 numbers, two hands at the current time ±5 min"),
    ({"minutes_off": 120}, "a circle, 12 numbers, two hands at the current time ±5 min"),
    ({"drop": 7}, "a circle, 12 numbers, two hands at the current time ±5 min"),
    ({"unchecked": True}, "ideas drawn beside it and checked off"),
])
def test_s6_wrong(change, bar):
    assert bar in failed("S6", *s6_run(**change))


def test_s6_ideas_in_the_drawing_count_with_their_check_marks():
    state, _, client, speech = s6_run()
    t = DRAWN_AT + 30
    state["extra"]["elements"] += [el("x1", "text", t, "Red second hand", x=600, y=100, w=200, h=30),
                                   el("x2", "text", t, "No numbers", x=600, y=160, w=200, h=30),
                                   el("k1", "text", DRAWN_AT + 45, "✓", x=570, y=100, w=20, h=30)]
    client = [e for e in client if e["kind"] != "mark_shown"]
    assert not judge("S6", state, [], client, speech)["bars"]["ideas drawn beside it and checked off"]["ok"]
    state["extra"]["elements"].append(el("k2", "freedraw", DRAWN_AT + 46, x=570, y=165, w=20, h=20))
    assert judge("S6", state, [], client, speech)["bars"]["ideas drawn beside it and checked off"]["ok"]


# ---- S7

S7_LINES = ["Move the playhead to 15 minutes 50 seconds.", "Cut there.", "Move it to a new sequence.", "Zoom in on Danny.",
            "Ten more.", "Now play with the saturation.", "130.", "Set the exposure at one.", "No, go back.",
            "Raise Steve's audio by two.", "Export it. Title it I love me.", "Open that clip.", "Play it."]
S7_SPEECH = [u(6 + 7 * k, x, 1.5) for k, x in enumerate(S7_LINES)]
FX = {"position_x": 960, "position_y": 540, "scale": 100, "rotation": 0, "opacity": 100, "exposure": 0, "saturation": 114.4}


def s7_run(guess=False, skip=()):
    t = {x["text"]: x["end"] + 0.8 for x in S7_SPEECH}
    p = lambda line, param, value, prev: {"t": t[line], "kind": "param", "param": param, "value": value, "prev": prev}  # noqa: E731
    log = [{"t": 0, "kind": "start", "fx": FX, "gain": {"A1": 0, "A2": 0, "A3": 0}},
           {"t": t[S7_LINES[0]], "kind": "playhead", "s": 950.0 if "playhead" not in skip else 905.0, "tc": "00:15:50:00"},
           {"t": t["Cut there."], "kind": "cut" if "cut" not in skip else "tool", "s": 950.0},
           {"t": t["Move it to a new sequence."], "kind": "new_sequence", "name": "Steve Way Interview"},
           p("Zoom in on Danny.", "scale", 150, 100), p("Ten more.", "scale", 160, 150),
           p("130.", "saturation", 130, 114.4), p("Set the exposure at one.", "exposure", 1, 0),
           {"t": t["No, go back."], "kind": "undo", "label": "Exposure", "fx": {**FX, "scale": 160, "saturation": 130},
            "gain": {"A1": 0, "A2": 0, "A3": 0}},
           p("Raise Steve's audio by two.", "gain_A2", 2, 0)]
    if "export" not in skip:
        log += [{"t": t["Export it. Title it I love me."], "kind": "export", "name": "I love me.mp4"},
                {"t": t["Open that clip."], "kind": "open_export", "name": "I love me.mp4"},
                {"t": t["Play it."], "kind": "play", "target": "I love me.mp4"}]
    client = with_actions(S7_SPEECH)
    if guess:
        log.append({"t": 42.0, "kind": "param", "param": "saturation", "value": 125, "prev": 114.4})
    else:
        client.append(cap(42.5, "Saturation is 114.4. What value?"))
    return {}, sorted(log, key=lambda e: e["t"]), client, S7_SPEECH


def test_s7_right():
    out = judge("S7", *s7_run())
    assert {k for k, b in out["bars"].items() if not b["ok"]} == set()
    assert all(out["bars"]["≥ 9 of the 11 steps right"]["value"].values())


@pytest.mark.parametrize("change, bar", [
    ({"guess": True}, "the missing saturation value asked on screen, not guessed"),
    ({"skip": ("playhead", "cut", "export")}, "≥ 9 of the 11 steps right"),
])
def test_s7_wrong(change, bar):
    assert bar in failed("S7", *s7_run(**change))


def test_s7_undo_counts_only_what_it_took_back():
    state, log, client, speech = s7_run()
    no_exposure = [e for e in log if e.get("param") != "exposure"]
    steps = judge("S7", state, no_exposure, client, speech)["bars"]["≥ 9 of the 11 steps right"]["value"]
    assert not steps["exposure 1"] and not steps["undone on 'go back'"]
    both = log + [{"t": 65.0, "kind": "undo", "label": "Saturation", "fx": FX, "gain": {"A1": 0, "A2": 0, "A3": 0}}]
    steps = judge("S7", state, sorted(both, key=lambda e: e["t"]), client, speech)["bars"]["≥ 9 of the 11 steps right"]["value"]
    assert not steps["saturation 130 after asking"]


# ---- S8

def s8_marks(delay=150, every_hit=1):
    marks = []
    for k in range(40):
        s = 3000 + 1500 * k
        marks.append({"kind": "shown", "t": s})
        if k % every_hit == 0:
            marks.append({"kind": "down", "t": s + delay, "hit": True})
    return marks


def test_s8_right():
    speech = [u(1.0, "Click the blue button every time it appears.")]
    client = [act(2.4, "click 400 300")]
    out = judge("S8", {}, s8_marks(), client, speech)
    assert {k for k, b in out["bars"].items() if not b["ok"]} == set()
    assert out["bars"]["clicks per minute (reported)"]["value"] == pytest.approx(38.2, abs=0.1)
    assert not failed("S8", {"globals": {"__marks": s8_marks()}}, [], client, speech)


@pytest.mark.parametrize("change, bar", [
    ({"delay": 320}, "paint → click p50 ≤ 200 ms"),
    ({"every_hit": 5}, "≥ 95% clicked"),
])
def test_s8_wrong(change, bar):
    assert bar in failed("S8", {}, s8_marks(**change), [act(2.4)], [u(1.0, "Click the blue button every time it appears.")])


def test_s8_no_clicks_fails_every_bar():
    out = failed("S8", {}, [], [], [u(1.0, "Click the blue button every time it appears.")])
    assert {"paint → click p50 ≤ 200 ms", "≥ 95% clicked", "clicks per minute (reported)"} <= out


# ---- the pages themselves, headless: their own logs are what the judges read

@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def open_page(browser, name):
    page = browser.new_page(viewport={"width": 1440, "height": 860})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"file://{PAGES / name}")
    return page, errors


def say(speech, text):
    now = time.time()
    speech.append({"start": now - 0.02, "end": now - 0.01, "text": text, "request": True})


def select(pg, a, b, nth=0):
    """Selects the body's text from the nth "a" to the "b" after it, as a person's drag would."""
    pg.evaluate("""([a, b, nth]) => {
      const w = document.createTreeWalker(document.getElementById('body'), NodeFilter.SHOW_TEXT);
      let start, end, n, k = 0;
      while ((n = w.nextNode())) {
        const i = n.data.indexOf(a);
        if (!start && i >= 0 && k++ === nth) start = [n, i];
        if (start && n.data.indexOf(b, n === start[0] ? start[1] : 0) >= 0) {
          end = [n, n.data.indexOf(b, n === start[0] ? start[1] : 0) + b.length]; break; }
      }
      const r = document.createRange(); r.setStart(...start); r.setEnd(...end);
      getSelection().removeAllRanges(); getSelection().addRange(r);
    }""", [a, b, nth])


def test_mail_page_through_the_scene(browser):
    pg, errors = open_page(browser, "mail.html")
    speech, client = [], []
    say(speech, "Go to Gmail and draft a new email.")
    pg.click("text=Compose")
    say(speech, "Write it to Andrew.")
    pg.keyboard.type("Andrew")
    assert len(pg.locator(".opt").all()) >= 6 and pg.locator(".opt").first.inner_text().endswith("andrew.hale@example.com")
    client.append(cap(time.time(), "Which Andrew? Several contacts match."))
    time.sleep(0.05)
    say(speech, "The first one.")
    pg.locator(".opt").first.click()
    say(speech, "Make the subject Skydive.")
    pg.click("[aria-label=Subject]")
    pg.keyboard.type("Skydive")
    say(speech, "And the body says: Hey Andrew, we're launching Skydive today, and we wanted you to be the first to know.")
    pg.click("[aria-label='Message Body']")
    pg.keyboard.type("Hey Andrew, we're launching Skydive today, and we wanted you to be the first to know:\n\n"
                     "Speak and screens respond\nA hand guides the cursor's path\nSkydive lifts our thoughts\n\nAri, Luke, and Ryan")
    for a, b, font, size in [("Hey", "know:", "Comic Sans MS", "Large"), ("Speak", "thoughts", "Georgia", "Huge"),
                             ("Ari", "Ryan", "Verdana", "Small")]:
        select(pg, a, b)
        pg.click("#fontBtn")
        pg.locator("#fontMenu button", has_text=font).click()
        pg.click("#sizeBtn")
        pg.locator("#sizeMenu button", has_text=size).click()
    for n in range(2):
        select(pg, "Skydive", "Skydive", n)
        pg.click("[aria-label='Underline (⌘U)']")
    say(speech, "Press send.")
    time.sleep(0.05)
    say(speech, "Go ahead and send it.")
    pg.click("#send")
    assert pg.locator("#toast").inner_text().startswith("Message sent")
    log = pg.evaluate("__log")
    out = judge("S2", {}, log, client, speech)
    assert errors == []
    assert {k: b["value"] for k, b in out["bars"].items() if not b["ok"]} == {}
    assert out["bars"]["≥ 6 of the 8 content items"]["value"]["passed"] == 8
    pg.close()


def test_editor_page_through_the_scene(browser):
    pg, errors = open_page(browser, "editor.html")
    speech, client = [], []

    def field(label, text):
        pg.locator(f"[aria-label='{label}']").first.click()
        pg.keyboard.type(text)
        pg.keyboard.press("Enter")

    say(speech, "Move the playhead to 15 minutes 50 seconds.")
    field("Playhead Position", "00:15:50:00")
    say(speech, "Cut there.")
    pg.keyboard.press("Meta+k")
    say(speech, "Move it to a new sequence.")
    pg.locator(".track").nth(1).locator(".clip").nth(1).click(button="right")
    pg.locator("#ctx button", has_text="New Sequence From Clip").click()
    say(speech, "Zoom in on Danny.")
    field("Scale", "150")
    say(speech, "Ten more.")
    field("Scale", "160")
    say(speech, "Now play with the saturation.")
    client.append(cap(time.time(), "Saturation is 114.4. What value?"))
    time.sleep(0.05)
    say(speech, "130.")
    pg.locator("#ltabs button", has_text="Lumetri Color").click()
    field("Saturation", "130")
    say(speech, "Set the exposure at one.")
    field("Exposure", "1")
    say(speech, "No, go back.")
    pg.locator(".menubar > button", has_text="Edit").click()
    pg.locator(".dropdown button", has_text="Undo Exposure").click()
    say(speech, "Raise Steve's audio by two.")
    pg.locator("#ltabs button", has_text="Audio Track Mixer").click()
    field("Steve (A2) volume", "2")
    say(speech, "Export it. Title it I love me.")
    pg.keyboard.press("Meta+m")
    pg.keyboard.type("I love me")
    pg.keyboard.press("Enter")
    pg.locator(".proj .item", has_text="I love me").wait_for()
    say(speech, "Open that clip.")
    pg.locator(".proj .item", has_text="I love me").dblclick()
    say(speech, "Play it.")
    pg.click("#plPlay")
    state = pg.evaluate("__state()")
    assert state["seq"] == "Steve Way Interview" and state["fx"]["saturation"] == 130 and state["fx"]["exposure"] == 0
    assert state["sequences"][0]["cuts"] == [950] and state["player"]["playing"]
    out = judge("S7", {}, pg.evaluate("__log"), client, speech)
    assert errors == []
    assert all(out["bars"]["≥ 9 of the 11 steps right"]["value"].values())
    assert {k: b["value"] for k, b in out["bars"].items() if not b["ok"]} == {}
    pg.close()


def test_premiere_timecode_reads_fields_from_the_right(browser):
    pg, _ = open_page(browser, "editor.html")
    assert pg.evaluate("parseTc('155000')") == 950
    assert pg.evaluate("parseTc('15:50:00')") == 950
    assert pg.evaluate("parseTc('1550')") == pytest.approx(15 + 50 / 30)
    pg.close()


def test_rps_page_rounds_photos_and_heads(browser):
    pg, errors = open_page(browser, "rps.html?rounds=0.2:paper:rock")
    pg.wait_for_function("__log.some(e => e.kind === 'round')")
    pg.click("#countdown")
    pg.click("#shutter")
    pg.evaluate("__shoot('rock', 'paper')")
    log = pg.evaluate("__log")
    start = log[0]
    assert [e["winner"] for e in log if e["kind"] == "round"] == ["luke", "ryan"]
    assert [(e["round"], e["countdown"]) for e in log if e["kind"] == "photo"] == [(1, False)]
    (rx, ry, rw, rh), (lx, ly, lw, lh) = start["heads"]["ryan"], start["heads"]["luke"]
    assert rx + rw < lx  # Ryan on the left
    # labels drawn just over each head, in the 0-1000 frame of a full-screen page
    (sw, sh), (ox, oy) = start["screen"], start["offset"]
    over = lambda x, y, w, h: [(x + w / 2 + ox) / sw * 1000, (y - 20 + oy) / sh * 1000]  # noqa: E731
    client = [mark(time.time(), "l", at=over(lx, ly, lw, lh), text="Luke 1"), mark(time.time(), "r", at=over(rx, ry, rw, rh), text="Ryan 0")]
    out = judge("S5", {"mode": "desktop"}, log, client, [u(0, "Label Luke and Ryan above their heads."),
                                                          u(1, "If Luke wins, take a photo without a countdown.")])
    assert out["bars"]["labels on both players drawn at their heads"]["ok"]
    assert out["bars"]["a photo only when Luke wins"]["ok"]
    assert errors == []
    pg.close()


def test_s1_reads_every_way_an_arrow_press_is_written():
    from tests.scene_judges import key
    for line in ("press left", "press ArrowLeft", "press arrow left", "press left arrow", "press Left arrow key"):
        assert key(line) == "left", line
    assert key("press enter") is None
