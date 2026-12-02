"""#81: amiga_find(address) keeps an address only when this Amiga proves itself there."""
import pytest

from amigent import machines, server
from amigent.errors import AmigaError


@pytest.fixture
def at(monkeypatch, machine_session):
    moved, state = [], {"greets": True, "key": True, "pinned": False, "cert": False}
    monkeypatch.setattr(machines, "move", lambda host, new: moved.append(new))
    monkeypatch.setattr(machines, "_greets", lambda h: state["greets"])
    monkeypatch.setattr(machines, "_proves_key", lambda h, key: state["key"])
    monkeypatch.setattr(machines, "_proves_certificate", lambda h, host: state["cert"])
    monkeypatch.setattr(machines.secret, "load_key", lambda host: "k" * 32)
    monkeypatch.setattr(machines.tls, "pinned", lambda host: type("P", (), {"exists": lambda self: state["pinned"]})())
    monkeypatch.setattr(machines, "address", lambda host: "192.0.2.7")
    return moved, state


def test_a_word_that_is_no_address_changes_nothing(at):
    moved, state = at
    state["greets"] = False  # a build number does not resolve, so nothing answers there
    for word in ("22dcdff", "A1200 ", "amiga-8e4d875e22bd5f31a34477e62a896c73"):
        with pytest.raises(AmigaError, match="stays 192.0.2.7"):
            server.amiga_find(word)
    assert moved == []


def test_kept_only_when_this_amiga_proves_itself(at):
    moved, state = at
    state["greets"] = False
    with pytest.raises(AmigaError, match="no amigentd answers"):
        server.amiga_find("192.0.2.9")
    state.update(greets=True, key=False)
    with pytest.raises(AmigaError, match="does not take this Amiga's key"):
        server.amiga_find("192.0.2.9")
    state.update(pinned=True, cert=False)
    with pytest.raises(AmigaError, match="certificate"):
        server.amiga_find("192.0.2.9")
    assert moved == []
    state.update(cert=True)
    assert "is at 192.0.2.9 now" in server.amiga_find(" 192.0.2.9 ")
    assert moved == ["192.0.2.9"]
