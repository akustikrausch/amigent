"""amiga_opus: the ARexx script for each action, and what the tool does with its job."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from amigent import opus, server
from amigent.errors import AmigaError


def test_every_script_finds_opus_5_first():
    for action, args in (("windows", {}), ("open", {"path": "RAM:"}), ("read", {"window": "7", "path": "RAM:"}),
                         ("list", {"window": "7"}), ("select", {"window": "7", "names": ["a"]}),
                         ("command", {"window": "7", "command": "Copy"}), ("close", {"window": "7"})):
        text = opus.script(action, **args)
        assert text.startswith("/*")  # ARexx takes nothing else for a script
        assert text.index("dopus version") < text.index("address value port")
        # these labels would hide ARexx's own functions of the same name
        assert "\nshow:" not in text and "wordpos" not in text


def test_paths_with_spaces_go_bare_to_new_and_quoted_to_read():
    assert "'lister new' 'Work:My Dir'" in opus.script("open", path="Work:My Dir")
    assert "'lister read 7' '\"Work:My Dir\"'" in opus.script("read", "7", "Work:My Dir")


def test_entries_come_back_in_an_upper_case_stem():
    assert "stem I.'" in opus.script("list", "7")


def test_quotes_in_names_stay_text():
    text = opus.script("select", "7", names=["it's; 'delete x'"])
    assert "upper('it''s; ''delete x''')" in text


def test_select_all_and_off():
    text = opus.script("select", "7", names=["*"], on=False)
    assert "if 1 | want.nm" in text and "'off'" in text


def test_command_names_source_and_dest():
    assert "'command wait source 7 dest 9' 'Copy'" in opus.script("command", "7", command="Copy", dest="9")
    assert "'command wait source 7' 'GetSizes'" in opus.script("command", "7", command="GetSizes")


@pytest.mark.parametrize("args", [
    ("fly",), ("list", "x"), ("list", ""), ("open", "", "nocolon"), ("open", "", 'RAM:a"b'), ("open", "", "RAM:a\nb"),
    ("select", "7"), ("command", "7"), ("command", "7", "", None, True, "Copy\nDelete"),
    ("command", "7", "", None, True, "Copy", "x"), ("open", "", "RAM:中"),
])
def test_what_is_refused(args):
    with pytest.raises(AmigaError):
        opus.script(*args)


@pytest.mark.parametrize("answer", ["7 RAM: (1 entries, 0 selected)", None])
def test_the_tool_runs_a_job_and_says_when_opus_waits(monkeypatch, machine_session, answer):
    written, started, deleted = {}, [], []
    monkeypatch.setattr(machine_session, "ctl", SimpleNamespace(write_file=written.__setitem__, exec=deleted.append))
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server, "_start_job", lambda c, title="": started.append(c) or 7)
    monkeypatch.setattr(server, "_wait_job", lambda n, wait: answer)
    said = server.amiga_opus("command", "7", command="Delete")
    (name, _), = written.items()
    assert started == [f"rx {name}\nDelete {name} QUIET"]
    assert said == answer if answer else "amiga_screen_text" in said and "job 7" in said
    assert deleted == (["Delete >NIL: RAM:amigent-job-7.#? QUIET"] if answer else [])
