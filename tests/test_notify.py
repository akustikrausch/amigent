"""amiga_notify, the job watcher and NOTICE on the command channel (#78)."""

import pytest

from amigent import channel, notices, server
from amigent.errors import AmigaError


def agent_notices():
    return [n for n in notices.since()["notices"] if n["kind"] == "agent"]


def test_the_agent_tells_the_user_and_is_rate_limited():
    assert server.amiga_notify("Build done, 0 warnings") == "notice posted"
    assert [n["text"] for n in agent_notices()] == ["Build done, 0 warnings"]
    assert "a moment ago" in server.amiga_notify("Build done, 0 warnings")
    server.amiga_notify("Second")
    server.amiga_notify("Third")
    with pytest.raises(AmigaError, match="too many notices"):
        server.amiga_notify("Fourth")
    with pytest.raises(AmigaError, match="empty"):
        server.amiga_notify(" \n ")


def test_the_agent_hears_when_the_user_turned_its_notices_off():
    notices.change(server._amiga_name(), {"kinds": {"agent": False}})
    assert "only listed" in server.amiga_notify("Done")


def test_the_job_watcher_tells_when_a_job_ends(monkeypatch):
    ended = iter([None, None, "5"])
    monkeypatch.setattr(server, "_job_ended", lambda number: next(ended))
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    started = []

    class Thread:
        def __init__(self, target, daemon):
            started.append(target)

        def start(self):
            pass

    monkeypatch.setattr(server.threading, "Thread", Thread)
    server._watch_job(7, "Lha x Big.lha RAM:")
    server._watch_job(7, "Lha x Big.lha RAM:")  # watched once
    assert len(started) == 1
    started[0]()
    told = [n["text"] for n in notices.since()["notices"] if n["kind"] == "job"]
    assert told == ["job 7 ended with rc 5: Lha x Big.lha RAM:"]
    assert not server._job_watch


def test_notice_goes_out_only_to_an_amigentd_that_knows_it():
    ch = channel.AmigaChannel("test", read_only=False)
    ch._sock = object()
    sent = []
    ch._request = lambda cmd, path="", *a, **k: sent.append((cmd, path))
    ch.sysinfo = lambda: {}
    with pytest.raises(AmigaError, match="no notice window"):
        ch.notice("x")
    assert sent == []
    ch.sysinfo = lambda: {"notice": "1"}
    ch.notice("Größe\n" + "x" * 300 + "€")
    assert sent[0][0] == channel.NOTICE == 57
    assert sent[0][1].startswith("Größe x") and len(sent[0][1]) == channel.NOTICE_MAX


def test_notice_is_not_on_the_read_only_list():
    ch = channel.AmigaChannel("test", read_only=True)
    ch.protocol = 6
    with pytest.raises(channel.ReadOnlyRefused):
        ch._allow(channel.NOTICE)
