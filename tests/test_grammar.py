from sky import grammar
from sky.protocol import parse_line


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
