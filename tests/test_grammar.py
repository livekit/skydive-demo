import pytest

from sky import grammar
from sky.grammar import match
from sky.protocol import INSTANT_LINES, parse_line


def test_instant_phrases():
    assert grammar.match("Scroll down.") == ["scroll down 1"]
    assert grammar.match("please scroll up a bit") == ["scroll up 1"]
    assert grammar.match("Go back!") == ["back"]
    assert grammar.match("Stop.") == grammar.STOP
    assert grammar.match("停下来") == grammar.STOP


def test_longer_requests_go_to_the_model():
    assert grammar.match("scroll down to the comments") is None
    assert grammar.match("go back to google and search") is None
    assert grammar.match("open wikipedia") is None


def test_every_instant_line_parses():
    for _, action in grammar._RULES:
        if action != grammar.STOP:
            for line in action:
                parse_line(line)


def test_parse_lines():
    assert parse_line('click "Search Wikipedia"').target == "Search Wikipedia"
    c = parse_line("click 500 120")
    assert (c.x, c.y) == (500, 120)
    assert parse_line("open wikipedia.org").target == "https://wikipedia.org"
    assert parse_line("scroll down 2").amount == 2
    assert parse_line("press cmd+a").text == "cmd+a"
    assert parse_line("press command + z").text == "command+z"  # 5 undos failed on the lone "+" (Roy, 12-21)


def test_stop_in_everyday_words():
    for said in ["Okay, stop clicking now.", "That's enough, thanks.", "Stop that.", "Cancel that.", "Sky, stop.",
                 "Please stop now.", "Wait, stop!", "Enough.", "Pause.", "Stop clicking the blue buttons", "请停下",
                 "Whoa, stop!", "Hold on, stop.", "Stop the clicking."]:
        assert grammar.match(said) == grammar.STOP, said


def test_no_stop_when_negated_or_asking_for_something():
    for said in ["Don't stop.", "Never stop", "That's not enough", "Pause the video", "Cancel my order",
                 "Search for bus stops", "Quit Chrome", "Stop, and search for LiveKit instead",
                 # verify4: these stopped the computer
                 "Stop playing the video.", "Can you pause it?", "Pause it.", "Stop sharing my screen.",
                 "Stop following him.", "Stop loading.", "Is that enough?"]:
        assert grammar.match(said) is None, said


def test_words_that_keep_the_computer_waiting():
    for said in ["Hold on.", "Wait.", "One sec.", "Hang on a second", "Pause it.", "Stop, that's the wrong one."]:
        assert grammar.asks_to_wait(said), said
    for said in ["Okay, go on.", "Nice, keep going.", "Don't stop.", "Click a second button",
                 # verify5: these kept the computer held until the user said more
                 "Stop playing the video.", "Keep going until I say stop.", "Stop sharing my screen."]:
        assert not grammar.asks_to_wait(said), said


def test_words_a_stop_may_follow():
    for said in ["No.", "Okay.", "Oh, hey.", "Sky.", "Alright."]:
        assert grammar.lead_in(said), said
    for said in ["", "Hold on.", "Alright, that'll do, thanks.", "Checkbox, or", "Nice, keep going."]:
        assert not grammar.lead_in(said), said


def test_repeating_click_requests():
    assert grammar.repeating_click("Click the blue button every time it appears.")
    assert grammar.repeating_click("Keep clicking every small link, checkbox or Undo link as soon as it appears.")
    assert grammar.repeating_click("Can you click Accept whenever it shows up?")
    assert grammar.repeating_click("Click the blue button every")  # Deepgram's interim, 0.7 s before the final
    assert not grammar.repeating_click("Don't click the button every time it appears")
    assert not grammar.repeating_click("Click on the search box as soon as the page loads")
    assert not grammar.repeating_click("Open Wikipedia and search for WebRTC.")


@pytest.mark.parametrize("said", ["Undo.", "Undo your change. Okay?", "So, basically, undo your change.", "Undo that, please.", "撤销"])
def test_undo_is_a_way_back_that_needs_no_model(said):
    # Roy (12-21): five undos written by Flash failed while he kept saying "undo your change".
    assert match(said) == ["press cmd+z"] and "press cmd+z" in INSTANT_LINES


def test_undo_with_more_to_do_goes_to_the_model():
    assert match("Undo the email and send it.") is None
