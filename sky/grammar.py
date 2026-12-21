"""Phrases that run without the model: matched on streaming transcripts, executed in ms."""

import re

STOP = "STOP"

_RULES: list[tuple[re.Pattern, list[str]]] = [
    (re.compile(r"(please )?scroll down( a bit| a little| more| again)?"), ["scroll down 1"]),
    (re.compile(r"(please )?scroll up( a bit| a little| more| again)?"), ["scroll up 1"]),
    (re.compile(r"(please )?(go )?back"), ["back"]),
    (re.compile(r"(please )?(go )?forward"), ["forward"]),
    (re.compile(r"(please )?(page down|next page)"), ["press pagedown"]),
    (re.compile(r"(please )?(page up|previous page)"), ["press pageup"]),
    # A way back the user always has (Roy, 12-21: Flash's five undos failed while he said "undo your change").
    (re.compile(r"((okay|ok|no|so|basically|just|please|now) )*(undo|撤销|撤回)( (that|it|this|your( last)? change|"
                r"the( last)? change|what you did|一下))?( (please|okay|ok|thanks))*"), ["press cmd+z"]),
]

# A stop in everyday words ("Okay, stop clicking now.", "That's enough, thanks.") with only fillers
# around it: "pause the video" or "cancel my order" ask for something on the screen and go to
# Gemini, which has its own stop tool. "Don't stop" never gets here: "don" is no filler.
_STOP_WORD = re.compile(r"\b(stop|halt|cancel|pause|quit|enough)\b")
_BEFORE = set("okay ok sky hey please now alright all right just oh wait no so and that s thats it is yeah yes "
              "hmm um uh actually well i said can could would will you whoa hold hang on".split())
_AFTER = set("it that this everything all now please thanks thank you sky right there here already for a second "
             "sec moment minute bit clicking typing scrolling doing working moving going what re are ok okay "
             "then again too stop the".split())
# "Stop clicking the buttons" asks for the work on the screen to stop; "Stop playing the video", "Stop sharing
# my screen" or "Stop following him" ask for something on the screen, and go to Gemini.
_WORK = set("clicking typing scrolling doing working moving going searching filling pressing opening selecting "
            "submitting sending deleting tapping checking ticking navigating browsing writing entering".split())
# Words asking for a pause, or a stop said in more words than the instant stop takes ("Stop, you're
# clicking the wrong button."): the computer stays held until the user says more or Gemini acts on them.
_WAIT = re.compile(r"\b(hold on|hold up|hang on|wait|(one|just a|give me a) (sec|second|moment|minute))\b")
_NOT = re.compile(r"\b(don t|dont|do not|never|not)\b")
_STOP_ZH = re.compile(r"(请)?(停|停下|停下来|别动|暂停|够了|取消)(吧|了)?")

# "Click the blue button every time it appears": a request to repeat a click, said in so many words.
# "every" alone, as Deepgram's interim "Click the blue button every" comes 0.6-0.8 s before the final.
_REPEAT = re.compile(r"\b(every|each time|whenever|keep (on )?clicking|until i say stop)\b")
_CLICK_ASK = re.compile(r"((okay|ok|sky|hey|please|so|now|can you|could you|would you|will you|i want you to) )*"
                        r"(keep (on )?)?(click|clicking|tap|tapping|tick|check)\b")


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s一-鿿]", " ", text.lower())).strip()


def is_stop(text: str) -> bool:
    t = normalize(text)
    if _STOP_ZH.fullmatch(t.replace(" ", "")):
        return True
    m = _STOP_WORD.search(t)
    if not m or not set(t[:m.start()].split()) <= _BEFORE:
        return False
    after = t[m.end():].split()
    if m[0] == "pause" and set(after) & {"it", "that", "this"}:
        return False  # "Pause it." is the video as often as the work; while work runs, the hold keeps it waiting
    if m[0] == "enough" and "?" in text:
        return False  # "Is that enough?"
    return set(after) <= _AFTER or after[0] in _WORK


def asks_to_wait(text: str) -> bool:
    t = normalize(text)
    if _WAIT.search(t):
        return True
    m = _STOP_WORD.search(t)
    if not m or _NOT.search(t) or re.search(r"\b(say|tell you( to)?) $", t[:m.start()]):
        return False  # "Keep going until I say stop." goes on
    after = t[m.end():].split()
    return not (after and after[0].endswith("ing") and after[0] not in _WORK)  # "Stop playing the video."


def lead_in(text: str) -> bool:
    """Only words that may come before a stop ("No.", "Okay.", "Oh, hey."): a stop may follow after a breath."""
    t = normalize(text)
    return bool(t) and set(t.split()) <= _BEFORE and not _WAIT.search(t)


def repeating_click(text: str) -> bool:
    t = normalize(text)
    return bool(_REPEAT.search(t) and _CLICK_ASK.match(t))


def match(text: str) -> list[str] | str | None:
    if is_stop(text):
        return STOP
    t = normalize(text)
    for pat, action in _RULES:
        if pat.fullmatch(t):
            return action
    return None
