"""Turns on the PC side (amigentd 1.8.0, protocol 7), against the fake Amiga."""

import time

import pytest

from amigent import turns
from amigent.amigentd import Amigentd
from amigent.channel import AmigaChannel, read_only_allows
from fakeamiga import FakeAmiga


@pytest.fixture
def amiga():
    fake = FakeAmiga()
    fake.protocol = 7
    fake.add("RAM:x", b"hello")
    yield fake
    fake.close()


def channel_as(amiga, monkeypatch, name):
    monkeypatch.setenv("AMIGENT_NAME", name)
    ch = AmigaChannel("127.0.0.1", amiga.port, timeout=5)
    ch.connect()
    return ch


def test_a_channel_names_itself_when_it_connects(amiga, monkeypatch):
    ch = channel_as(amiga, monkeypatch, "Claude on PC")
    assert ("Claude on PC", "A", turns.NAME) in amiga.hands_seen
    ch.close()


def test_an_older_amigentd_is_never_sent_hands(amiga, monkeypatch):
    amiga.protocol = 6
    ch = channel_as(amiga, monkeypatch, "Claude")
    ch.exec("Echo hi")
    assert amiga.hands_seen == []
    with pytest.raises(Exception, match="turns need amigentd 1.8.0"):
        ch.hands(turns.ASK)


def test_a_turn_keeps_another_agent_off_but_lets_it_look(amiga, monkeypatch):
    alpha = channel_as(amiga, monkeypatch, "Alpha")
    report = turns.take(alpha, seconds=60, priority=50, why="installing")
    assert report.state == "turn" and report.turn.name == "Alpha" and report.turn.why == "installing"
    beta = channel_as(amiga, monkeypatch, "Beta")
    assert beta.read_file("RAM:x") == b"hello"  # looking needs no turn
    with pytest.raises(turns.TurnRefused) as refused:
        beta.write_file("RAM:y", b"data")
    assert refused.value.reason == "busy"
    assert "Alpha has this Amiga" in str(refused.value)
    assert "RAM:y" not in amiga.files
    assert beta.read_file("RAM:x") == b"hello"  # the refused payload went, the next request lines up
    monkeypatch.setenv("AMIGENT_NAME", "Alpha")
    alpha.hands(turns.GIVE)
    monkeypatch.setenv("AMIGENT_NAME", "Beta")
    beta.write_file("RAM:y", b"data")
    assert amiga.files["RAM:y"] == b"data"


def test_waiting_in_line_gets_the_turn_when_it_is_given_back(amiga, monkeypatch):
    alpha = channel_as(amiga, monkeypatch, "Alpha")
    turns.take(alpha, seconds=60)
    beta = channel_as(amiga, monkeypatch, "Beta")
    report = turns.take(beta, seconds=60, wait=True, timeout=0.2, poll=0.05)
    assert report.state != "turn"
    assert amiga.turn_line == []  # gave up: left the line again
    first = beta.hands(turns.TAKE, priority=50, seconds=60, flags=turns.WAIT)
    assert first.state == "line" and first.place == 1
    amiga.turn = None  # Alpha's turn ran out
    report = turns.take(beta, seconds=60, wait=True, timeout=2, poll=0.05)
    assert report.state == "turn"


def test_the_person_at_the_amiga_makes_a_command_wait_a_moment(amiga, monkeypatch):
    ch = channel_as(amiga, monkeypatch, "Alpha")
    amiga.person_until = time.monotonic() + 1.2
    start = time.monotonic()
    result = ch.exec("Echo after the person")
    assert result.rc == 0
    assert time.monotonic() - start >= 1.0


def test_hands_off_is_not_waited_out(amiga, monkeypatch):
    ch = channel_as(amiga, monkeypatch, "Alpha")
    amiga.hands_off = True
    with pytest.raises(turns.TurnRefused) as refused:
        ch.exec("Echo nope")
    assert refused.value.reason == "handsoff"
    assert "hands off" in turns.explain(refused.value).lower()
    assert ch.hands(turns.ASK).hands_off


def test_the_screen_connection_names_itself_and_says_why_input_was_refused(amiga, monkeypatch):
    monkeypatch.setenv("AMIGENT_NAME", "Alpha")
    alpha = AmigaChannel("127.0.0.1", amiga.port, timeout=5)
    turns.take(alpha, seconds=60, why="testing")
    monkeypatch.setenv("AMIGENT_NAME", "Beta")
    screen = Amigentd("127.0.0.1", amiga.port, timeout=5)
    screen.connect()
    assert ("Beta", "A", turns.NAME) in amiga.hands_seen
    with pytest.raises(turns.TurnRefused, match="Alpha has this Amiga"):
        screen.move(10, 10)
    screen.set_buttons(0)  # letting go is always allowed
    screen.close()


def test_a_person_at_the_remote_desktop_is_never_held_back(amiga, monkeypatch):
    monkeypatch.setenv("AMIGENT_NAME", "Alpha")
    alpha = AmigaChannel("127.0.0.1", amiga.port, timeout=5)
    turns.take(alpha, seconds=60)
    monkeypatch.setenv("AMIGENT_NAME", "Anna")
    turns.set_identity("", turns.PERSON)
    try:
        screen = Amigentd("127.0.0.1", amiga.port, timeout=5)
        screen.connect()
        screen.move(10, 10)
        screen.close()
    finally:
        turns.set_identity("", turns.AGENT)


def test_read_only_channels_may_still_name_themselves_and_ask():
    assert read_only_allows(7, turns.HANDS)
    assert not read_only_allows(6, turns.HANDS)


def test_identity_is_clean_and_short(monkeypatch):
    monkeypatch.setenv("AMIGENT_NAME", "  a\tname   with   spaces " + "x" * 60)
    name, kind = turns.identity()
    assert "\t" not in name and len(name) <= turns.NAME_MAX and name.startswith("a name with spaces")
    monkeypatch.delenv("AMIGENT_NAME")
    name, _ = turns.identity()
    assert name.startswith("AI agent on ")


def test_a_report_reads_as_sentences():
    report = turns.parse(["you\tBeta\tline\t1\tbusy: Alpha has this Amiga",
                          "turn\tAlpha\tA\t50\t40\t20\tinstalling WHDLoad",
                          "line\t1\tBeta\tA\t50\t3",
                          "handsoff\t0", "person\t2\t3", "handskey\tctrl alt h"])
    text = "\n".join(report.lines())
    assert "Turn: Alpha, agent, priority 50, 40 s left, held 20 s: installing WHDLoad" in text
    assert "In line #1: Beta" in text
    assert "Someone used the Amiga's mouse or keyboard 2 s ago" in text
    assert text.endswith("You are Beta: You are #1 in line. busy: Alpha has this Amiga")


def test_refusal_reasons_and_wait_hints():
    e = turns.TurnRefused("person: someone is using the Amiga's mouse or keyboard; try again in 2 s", 3)
    assert e.reason == "person" and e.wait_hint() == 2.0
    assert turns.TurnRefused("taken: X took over this Amiga 3 s ago. busy: X has", 3).reason == "taken"


def test_explain_distinguishes_a_taken_turn_from_a_busy_amiga():
    taken = turns.TurnRefused("taken: Alpha took over this Amiga", 3)
    busy = turns.TurnRefused("busy: Alpha has this Amiga", 3)

    assert turns.explain(taken) == (
        "taken: Alpha took over this Amiga. "
        "Check who has control with amiga_turn(action='status') before continuing."
    )
    assert turns.explain(busy) == (
        "busy: Alpha has this Amiga. amiga_turn(action='take', wait=True) waits in line for the turn."
    )


def test_a_sequence_of_steps_holds_a_short_turn_and_gives_it_back(amiga, monkeypatch, machine_session):
    from amigent import server
    from amigent.channel import Commands
    monkeypatch.setenv("AMIGENT_NAME", "Alpha")
    machine_session.ctl = Commands("127.0.0.1", screen_port=amiga.port)
    during = []
    monkeypatch.setattr(server, "amiga_key", lambda k: during.append(amiga.turn and amiga.turn["name"]) or "pressed")
    out = server.amiga_do([{"key": "return"}, {"key": "esc"}])
    assert "1. pressed" in out[0] and "2. pressed" in out[0]
    assert during == ["Alpha", "Alpha"]
    assert amiga.turn is None  # given back


def test_a_sequence_waits_for_another_agents_turn(amiga, monkeypatch, machine_session):
    from amigent import server
    from amigent.channel import Commands
    monkeypatch.setenv("AMIGENT_NAME", "Beta")
    other = AmigaChannel("127.0.0.1", amiga.port, timeout=5)
    turns.take(other, seconds=60, why="installing")
    monkeypatch.setenv("AMIGENT_NAME", "Alpha")
    machine_session.ctl = Commands("127.0.0.1", screen_port=amiga.port)
    monkeypatch.setattr(turns, "take", lambda ch, **kw: ch.hands(turns.TAKE, priority=50, seconds=30,
                                                                  flags=turns.WAIT))
    monkeypatch.setattr(server, "amiga_key", lambda k: "pressed")
    with pytest.raises(turns.TurnRefused, match="Beta has this Amiga"):
        server.amiga_do([{"key": "return"}])
