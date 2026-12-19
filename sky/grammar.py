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
]

# A stop in everyday words ("Okay, stop clicking now.", "That's enough, thanks.") with only fillers
# around it: "pause the video" or "cancel my order" ask for something on the screen and go to
# Gemini, which has its own stop tool. "Don't stop" never gets here: "don" is no filler.
_STOP_WORD = re.compile(r"\b(stop|halt|cancel|pause|quit|enough)\b")
_BEFORE = set("okay ok sky hey please now alright all right just oh wait no so and that s thats it is yeah yes "
              "hmm um uh actually well i said can could would will you".split())
_AFTER = set("it that this everything all now please thanks thank you sky right there here already for a second "
             "sec moment minute bit clicking typing scrolling doing working moving going what re are ok okay "
             "then again too stop".split())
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
    return set(after) <= _AFTER or after[0].endswith("ing")  # "stop clicking the buttons"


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
