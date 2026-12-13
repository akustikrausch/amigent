import asyncio

import pytest

from amigent import modplay, roster, server, turns
from amigent.amigactl import ExecResult
from amigent.channel import EXEC, WRITE
from amigent.errors import AmigaError

PATH = "Work:Music/My Demo.mod"


class Player:
    connected = True

    def __init__(self, reports):
        self.reports = iter(reports)
        self.calls = []

    def hands(self, action, **kwargs):
        self.calls.append(action)
        return next(self.reports)

    def stat(self, path):
        self.calls.append(("stat", path))
        return {"type": "file"}

    def close(self):
        pass


@pytest.fixture
def call(monkeypatch):
    def invoke(reply=None, *, reports=None, path=PATH):
        entry = roster.remember("A1200 Test", "192.0.2.120")
        session, _ = server.sessions.resolve(entry["id"])
        player = Player(reports if reports is not None else [
            turns.Report(state="free"), turns.Report(state="turn"),
            turns.Report(state="turn"), turns.Report(state="free")
        ])
        monkeypatch.setattr(session, "ctl", player)
        batches = []

        def exchange(ctl, requests):
            assert ctl is player
            batches.append(requests)
            if isinstance(reply, Exception):
                raise reply
            return [None, reply, ExecResult(0, "")]

        monkeypatch.setattr(server, "perform", exchange)
        try:
            result = asyncio.run(server.mcp.call_tool(
                "amiga_play_mod", {"machine": entry["id"], "path": path}))
        finally:
            session.lookout._pool.shutdown(wait=True)
        return str(result), player.calls, batches
    return invoke


def test_installed_mcp_tool_checks_exact_mod_and_runs_only_once(call):
    result, calls, batches = call(ExecResult(0, "AMIGENT_MOD:playing\n"))
    assert "playing: HippoPlayer reports this MOD is playing" in result
    assert calls == [turns.ASK, ("stat", PATH), turns.TAKE, turns.ASK, turns.GIVE]
    [requests] = batches
    assert [r.cmd for r in requests] == [WRITE, EXEC, EXEC]
    temp = requests[0].path
    assert temp.startswith("RAM:")
    assert requests[1].path == f"rx {temp}"
    assert requests[2].path == f"Delete >NIL: {temp} QUIET"
    script = requests[0].payload.decode("latin-1")
    assert "wanted = 'Work:Music/My Demo.mod'" in script
    assert "'PLAY'" in script and "'PLAY '" not in script
    assert "'GET PLAY'" in script and "'GET FNAM'" in script
    assert "translate(result) ~= translate(wanted)" in script


@pytest.mark.parametrize("reply, state", [
    (ExecResult(0, "AMIGENT_MOD:player_unavailable"), "player_unavailable"),
    (ExecResult(0, "AMIGENT_MOD:player_busy"), "player_busy"),
    (ExecResult(0, "AMIGENT_MOD:already_playing"), "already_playing"),
    (ExecResult(0, "AMIGENT_MOD:not_verified"), "not_verified"),
    (ExecResult(0, ""), "not_verified"),
    (ExecResult(10, "AMIGENT_MOD:playing"), "not_verified"),
    (ExecResult(0, "AMIGENT_MOD:playing\nAMIGENT_MOD:not_verified"), "not_verified"),
])
def test_mcp_does_not_infer_playback_from_command_success(call, reply, state):
    result, _, batches = call(reply)
    assert f"{state}:" in result
    assert len(batches) == 1


@pytest.mark.parametrize("before", [
    turns.Report(state="busy"),
    turns.Report(state="free", hands_off=True),
    turns.Report(state="free", person_seconds=0, presence=5),
])
def test_never_runs_against_user_control(call, before):
    result, calls, batches = call(reports=[before])
    assert "stopped:" in result
    assert calls == [turns.ASK]
    assert not batches


def test_stop_if_control_is_taken_after_getting_turn(call):
    result, calls, batches = call(reports=[
        turns.Report(state="free"), turns.Report(state="turn"),
        turns.Report(state="busy"), turns.Report(state="busy")
    ])
    assert "stopped:" in result and not batches
    assert calls[-1] == turns.GIVE


def test_no_retry_after_transport_failure(call):
    result, calls, batches = call(EOFError("lost reply"))
    assert "not_verified" in result and "Not retried" in result
    assert len(batches) == 1 and calls[-1] == turns.GIVE


@pytest.mark.parametrize("path", [
    "demo.mod", "Work:../demo.mod", "https://example.net/demo.mod",
    "Work:#?.mod", "Work:demo\n.mod", "Work:demo.exe", "Work:🎵.mod"
])
def test_refuses_nonliteral_or_wrong_format(path):
    with pytest.raises(AmigaError):
        modplay.script(path)


def test_quotes_are_literals_and_classic_mod_prefix_is_supported():
    assert b"wanted = 'Work:Music/MOD.Rock ''n'' Roll'" in modplay.script("Work:Music/MOD.Rock 'n' Roll")


def test_existing_turn_is_not_released(call):
    result, calls, batches = call(ExecResult(0, "AMIGENT_MOD:already_playing"),
                                   reports=[turns.Report(state="turn"), turns.Report(state="turn")])
    assert "already_playing" in result and len(batches) == 1
    assert calls == [turns.ASK, ("stat", PATH), turns.ASK]
