from revocamen.asked import assignment, looks_automatic

RELAY = """<relay reason="spawn">Standard words.
<cited author="user">old wish</cited>
<cited author="coordinator">what I said</cited>
<cited author="user">newer &lt;b&gt; wish</cited>
<note>Fix the menu &amp; test it.</note>
More standard words.</relay>"""
WAKE = '<wake reason="x"><message trigger="true" from="human">go on</message></wake>'


def test_plain_requests_stay_as_they_are() -> None:
    assert assignment(["a <note>b</note>", "c"]) == "a <note>b</note>\n\nc"


def test_the_assignment_comes_first() -> None:
    text = assignment([RELAY, WAKE])
    order = ["Fix the menu & test it.", "go on", "newer <b> wish", "old wish"]
    assert [text.index(part) for part in order] == sorted(text.index(part) for part in order)
    assert "Standard words" not in text and "what I said" not in text


def test_what_is_not_understood_is_passed_on() -> None:
    assert "do this" in assignment(["<project_claude_message>do this</project_claude_message>"])
    assert "do that" in assignment([RELAY, "do that"])


def test_automatic_messages() -> None:
    assert looks_automatic(RELAY)
    assert looks_automatic("<project_claude_message>x")
    assert looks_automatic("[auto-continue] go on")
    assert not looks_automatic(WAKE)  # the person's own message is in it
    assert not looks_automatic("fix the <relay> tag")
