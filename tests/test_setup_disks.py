"""amigent-setup --allow-disks / --no-disks: ALLOWDISKS on amigentd's start line, only with consent."""

import pytest

from amigent import setup
from amigent.errors import AmigaError

STARTUP = ("; user startup\nIF EXISTS C:amigentd\nEndIf\n"
           "RUN >NIL: C:amigentd TLSONLY ; started by Amigent\nRUN >NIL: C:other\n")


def test_switch_on_and_off_keeps_everything_else():
    on, changed = setup.startup_switch(STARTUP, "ALLOWDISKS", True)
    assert changed
    assert "RUN >NIL: C:amigentd TLSONLY ALLOWDISKS ; started by Amigent\n" in on
    assert on.replace(" ALLOWDISKS", "") == STARTUP
    again, changed = setup.startup_switch(on, "ALLOWDISKS", True)
    assert not changed and again == on
    off, changed = setup.startup_switch(on, "ALLOWDISKS", False)
    assert changed and off == STARTUP
    assert setup.startup_switch(STARTUP, "ALLOWDISKS", False) == (STARTUP, False)


def test_crlf_and_quotes():
    text = 'RUN >NIL: C:amigentd KEY "S:a;b.key"\r\n'
    on, _ = setup.startup_switch(text, "ALLOWDISKS", True)
    assert on == 'RUN >NIL: C:amigentd KEY "S:a;b.key" ALLOWDISKS\r\n'


def test_no_daemon_line():
    with pytest.raises(AmigaError, match="no line"):
        setup.startup_switch("; nothing\n", "ALLOWDISKS", True)


class Channel:
    files = {}

    def __init__(self, host, timeout=30):
        self.info = {"disks": "0"}

    def connect(self):
        pass

    def close(self):
        pass

    def read_file(self, path):
        return Channel.files[path]

    def write_file(self, path, data):
        Channel.files[path] = data

    def sysinfo(self):
        return self.info


@pytest.fixture
def amiga(monkeypatch):
    Channel.files = {"S:User-Startup": STARTUP.encode()}
    monkeypatch.setattr(setup, "AmigaChannel", Channel)
    return Channel.files


def test_allow_asks_and_needs_yes(amiga, capsys):
    assert setup.disks_switch("A1", True, ask=lambda q: "no", interactive=True) == 1
    assert amiga["S:User-Startup"] == STARTUP.encode()
    assert "Left off" in capsys.readouterr().out
    assert setup.disks_switch("A1", True, ask=lambda q: "yes", interactive=True) == 0
    assert b"C:amigentd TLSONLY ALLOWDISKS" in amiga["S:User-Startup"]
    assert amiga["S:User-Startup.pre-allowdisks"] == STARTUP.encode()
    out = capsys.readouterr().out
    assert "ALLOWDISKS is on" in out and "starts again" in out


def test_never_without_a_person(amiga):
    asked = []
    assert setup.disks_switch("A1", True, ask=asked.append, interactive=False) == 1
    assert not asked and amiga["S:User-Startup"] == STARTUP.encode()


def test_off_needs_no_question(amiga):
    amiga["S:User-Startup"] = STARTUP.replace("TLSONLY", "TLSONLY ALLOWDISKS").encode()
    assert setup.disks_switch("A1", False, ask=lambda q: pytest.fail("asked")) == 0
    assert amiga["S:User-Startup"] == STARTUP.encode()
