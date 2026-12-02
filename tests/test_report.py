"""The problem report (#77): facts, placeholders, never a secret, nothing sent."""

import base64
import json
import urllib.request
import zipfile

import pytest

from amigent import journal, machines, report, secret, server
from amigent.errors import AmigaError

PRIVATE = "-----BEGIN EC PRIVATE KEY-----\nMHcCAQEEIBadBadBad\n-----END EC PRIVATE KEY-----"


@pytest.fixture
def amiga(private_config, monkeypatch):
    monkeypatch.delenv("AMIGENT_KEY", raising=False)
    machines.remember("Workshop", "192.0.2.50")
    secret.save_key("Sup3rSecretKeyValue", "Workshop")
    ident = machines.identity("Workshop")
    diary = journal.Journal(private_config / "journal")
    monkeypatch.setattr(server, "diary", diary)
    diary.add(ident, "start HiP", now=1_700_000_000)
    diary.add(ident, "put RAM:x", ok=False, now=1_700_000_060,
              error="cannot reach amigentd at 192.0.2.50:6801: timed out (key Sup3rSecretKeyValue)")
    return ident


def facts(**kw):
    info = {"os": "3.2.3", "cpu": "68030", "host": "192.0.2.50", "note": PRIVATE + " token=abcdef123456"}
    return report.collect("Workshop", sysinfo=lambda: info,
                          volumes=lambda: [{"name": "Work:", "free": 10, "capacity": 20}], **kw)


def test_the_report_has_the_facts_and_the_error_with_its_time(amiga):
    text = report.render(facts()).text
    for part in ("== Versions ==", "== Connection ==", "== Recent calls ==", "== Errors ==", "== Amiga ==",
                 "== Volumes ==", "start HiP", "FAILED put RAM:x", "timed out", "os: 3.2.3", "Work: 10 free of 20"):
        assert part in text
    assert "2023-11-14" in text  # the time stamp of the calls


def test_secrets_are_never_in_it_whatever_is_shown(amiga, monkeypatch):
    monkeypatch.setenv("AMIGENT_POWER_CMD", "curl -H 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlMTIz' x")
    rendered = report.render(facts(secrets=("viewer-token-123",)), set(report.GROUPS))
    for leak in ("Sup3rSecretKeyValue", "MHcCAQEEIBadBadBad", "abcdef123456", "eyJhbGciOiJIUzI1NiJ9", "curl -H"):
        assert leak not in rendered.text
    assert report.SECRET in rendered.text
    assert "AMIGENT_POWER_CMD: set" in rendered.text


def test_names_and_addresses_become_stable_placeholders(amiga):
    text = report.render(facts()).text
    assert "192.0.2.50" not in text and "Workshop" not in text and amiga not in text
    assert text.count("<address-1>") >= 3  # the saved address, the error text and SYSINFO: one placeholder
    assert "<amiga-1>" in text
    assert "cannot reach amigentd at <address-1>:6801: timed out" in text  # the error stays readable
    shown = report.render(facts(), {"names", "addresses"}).text
    assert "192.0.2.50" in shown and "Workshop" in shown


def test_times_and_loopback_are_not_addresses():
    hider = report.Hider(set(), set())
    text = hider.hide("at 10:11:12 from 127.0.0.1 and ::1, really fe80::1ff:fe23:4567:890a and 10.0.0.7")
    assert "10:11:12" in text and "127.0.0.1" in text and "<address-1>" in text and "<address-2>" in text
    assert "fe80" not in text and "10.0.0.7" not in text
    assert "Linux-6.18.33.2-microsoft" in hider.hide("Linux-6.18.33.2-microsoft")  # a version, no address


def test_home_folders_are_hidden_unless_chosen():
    hider = report.Hider(set(), set())
    assert hider.hide("open /home/alice/x.txt and C:\\Users\\Bob\\y") == "open <home>/x.txt and <home>\\y"
    assert "/home/alice" in report.Hider({"paths"}, set()).hide("open /home/alice/x.txt")


def test_model_names_stay(private_config):
    machines.remember("A1200", "10.0.0.5")
    text = report.render(report.collect("A1200")).text
    assert "A1200" in text and "10.0.0.5" not in text


def test_a_section_from_elsewhere_and_one_that_fails(amiga, monkeypatch):
    monkeypatch.setattr(report, "SECTIONS", {})
    report.add_section("Before the freeze", lambda host: ["task X waited on 192.0.2.50"])
    report.add_section("Broken", lambda host: 1 / 0)
    text = report.render(facts()).text
    assert "== Before the freeze ==" in text and "task X waited on <address-1>" in text
    assert "not available: division by zero" in text


def test_a_picture_only_when_chosen(amiga, tmp_path):
    shot = facts(picture=lambda: b"\x89PNG fake")
    assert report.render(shot).picture is None
    rendered = report.render(shot, {"pictures"})
    path = report.save(rendered, tmp_path / "r.txt")
    assert path.suffix == ".zip"
    with zipfile.ZipFile(path) as z:
        assert z.read("screen.png") == b"\x89PNG fake" and "Sup3r" not in z.read("report.txt").decode()


def test_failed_tools_keep_their_error_in_the_journal(private_config, monkeypatch):
    diary = journal.Journal(private_config / "journal")
    monkeypatch.setattr(server, "diary", diary)

    def amiga_fails():
        raise AmigaError("the disk is full")
    with pytest.raises(AmigaError):
        server._noted(amiga_fails)()
    entry = diary.recent(server._amiga_name())[-1]
    assert entry["failed"] and entry["error"] == "the disk is full"


def test_the_tool_previews_first_and_saves_on_request(amiga, private_config, monkeypatch):
    def offline(fn):
        raise AmigaError("cannot reach amigentd")
    monkeypatch.setattr(server, "_with_ctl", offline)
    preview = server.amiga_report()
    assert "Preview only, nothing saved" in preview and "not available: cannot reach amigentd" in preview
    assert not (private_config / "reports").exists()
    said = server.amiga_report(save=True)
    saved = list((private_config / "reports").iterdir())
    assert len(saved) == 1 and str(saved[0]) in said
    assert "Sup3rSecretKeyValue" not in saved[0].read_text()


def test_the_remote_desktop_previews_and_saves(amiga, monkeypatch):
    from amigent.viewer import Viewer
    machines.remember("Bench", "127.0.0.1")  # the viewer's own picture line stays on this PC
    secret.save_key("Sup3rSecretKeyValue", "Bench")

    class Ctl:
        def sysinfo(self):
            return {"os": "3.2", "bsdsocket": "Roadshow, DHCP from 192.0.2.1"}

        def volumes(self):
            return []
    viewer = Viewer("Bench", screen_port=1)
    viewer.start(0)
    monkeypatch.setattr(viewer, "ctl", Ctl())
    monkeypatch.setattr(viewer, "_ctl", lambda fn: fn())

    def post(body):
        request = urllib.request.Request(f"http://127.0.0.1:{viewer.port}/api/report?t={viewer.token}",
                                         data=json.dumps(body).encode(), method="POST")
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.headers, reply.read()
    _, data = post({"save": False})
    preview = json.loads(data)
    assert "os: 3.2" in preview["text"] and preview["found"]["addresses"] >= 1
    assert viewer.token not in preview["text"] and "Sup3rSecretKeyValue" not in preview["text"]
    picture = "data:image/png;base64," + base64.b64encode(b"\x89PNG page").decode()
    headers, data = post({"save": True, "pictures": True, "picture": picture, "names": True})
    assert headers["Content-Type"] == "application/zip"
    assert "amigent-report-" in headers["Content-Disposition"]
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as z:
        assert z.read("screen.png") == b"\x89PNG page"
        assert "Bench" in z.read("report.txt").decode() and "192.0.2.1" not in z.read("report.txt").decode()

