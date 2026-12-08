"""Finding an Amiga by its key (finder.py): only the key holder gets an answer,
only the Amiga with the key can give one, and nothing else counts."""

import socket
import threading

import pytest

from amigent import finder, machines


class FakeAmiga:
    """amigentd's UDP side as docs/PROTOCOL.md "find" describes it, on 127.0.0.1."""

    def __init__(self, key: bytes, name="A1200", tamper=False):
        self.key, self.name, self.tamper = key, name, tamper
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.questions = self.answers = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                data, peer = self.sock.recvfrom(512)
            except OSError:
                continue
            self.questions += 1
            if len(data) != 38 or data[:6] != finder.ASK or finder.question(self.key, data[6:22]) != data:
                continue  # a stranger: silence
            reply = finder.answer(self.key, data[6:22], port=self.port, width=1920, height=1080, name=self.name)
            if self.tamper:
                reply = reply[:-20] + b"X" + reply[-19:]
            self.answers += 1
            self.sock.sendto(reply, peer)

    def close(self):
        self.stop.set()
        self.thread.join()
        self.sock.close()


@pytest.fixture
def amiga():
    a = FakeAmiga(b"secret key")
    yield a
    a.close()


SEARCH = finder.search  # the real one: conftest keeps every other test off the network


def ask(amiga, keys, **kw):
    return SEARCH(keys, port=amiga.port, wait=0.6, sweep=False, extra=["127.0.0.1"], **kw)


def test_the_key_holder_finds_it_with_what_it_says(amiga):
    found = ask(amiga, {"a1200": "secret key"})
    assert len(found) == 1
    hit = found[0]
    assert (hit.label, hit.address, hit.port, hit.width, hit.height, hit.name, hit.version) == \
        ("a1200", "127.0.0.1", amiga.port, 1920, 1080, "A1200", "1.8.0")


def test_a_wrong_key_gets_silence(amiga):
    assert ask(amiga, {"other": "not the key"}) == []
    assert amiga.questions >= 1 and amiga.answers == 0


def test_several_keys_one_question_each(amiga):
    found = ask(amiga, {"x": "nope", "a1200": "secret key", "y": "nope either"})
    assert [f.label for f in found] == ["a1200"]


def test_a_forged_or_stale_answer_does_not_count():
    key, nonce = b"k", b"n" * 16
    good = finder.answer(key, nonce, name="A500")
    assert finder.read_answer(good, key, nonce)["name"] == "A500"
    assert finder.read_answer(good, b"other key", nonce) is None  # someone else's Amiga
    assert finder.read_answer(good, key, b"m" * 16) is None  # an answer to another question
    assert finder.read_answer(good[:-1] + bytes([good[-1] ^ 1]), key, nonce) is None
    assert finder.read_answer(good[:30], key, nonce) is None


def test_a_tampered_answer_is_ignored():
    a = FakeAmiga(b"secret key", tamper=True)
    try:
        assert ask(a, {"a1200": "secret key"}) == []
        assert a.answers >= 1
    finally:
        a.close()


def test_the_question_never_carries_the_key():
    q = finder.question(b"hunter2", b"\0" * 16)
    assert b"hunter2" not in q and len(q) == 38


def test_relocate_moves_to_where_the_key_answers(monkeypatch):
    moved = []
    monkeypatch.setattr(machines, "address", lambda host: "192.0.2.10")
    monkeypatch.setattr(machines.secret, "load_key", lambda host: "secret key")
    monkeypatch.setattr(machines, "move", lambda host, new: moved.append((host, new)))
    monkeypatch.setattr(machines.finder, "search",
                        lambda keys, **kw: [finder.Found("A1200", "192.0.2.77", 6801, 6802, 7, False,
                                                         640, 256, "", "1.8.0")])
    monkeypatch.setattr(machines, "scan", lambda: pytest.fail("no sweep when the key answered"))
    machines.forget_search("A1200")
    assert machines.relocate("A1200") == "192.0.2.77"
    assert moved == [("A1200", "192.0.2.77")]


def test_relocate_stays_when_it_answers_where_it_was(monkeypatch):
    monkeypatch.setattr(machines, "address", lambda host: "192.0.2.10")
    monkeypatch.setattr(machines.secret, "load_key", lambda host: "secret key")
    monkeypatch.setattr(machines, "move", lambda host, new: pytest.fail("nothing moved"))
    monkeypatch.setattr(machines.finder, "search",
                        lambda keys, **kw: [finder.Found("A1200", "192.0.2.10", 6801, 0, 7, False,
                                                         640, 256, "", "1.8.0")])
    machines.forget_search("A1200")
    assert machines.relocate("A1200") is None
