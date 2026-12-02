"""Your Amigas as a live dashboard (#72) and the notices (#78), without an Amiga."""

import json
import threading
import time
import urllib.error
import urllib.request
import zlib

import pytest

from amigent import dashboard, fleet, notices
from amigent.amigactl import AmigaError, ExecResult

# ---------------------------------------------------------------- the card's logic


def sysinfo(**fields):
    base = {"uptime": "1000", "daemon_uptime": "900", "chip_free": "800000", "chip_total": "2097152",
            "fast_free": "50000000", "fast_total": "134217728", "pointer": "10\t10\t640\t256"}
    base.update({k: str(v) for k, v in fields.items()})
    return base


def test_a_restart_and_a_new_guru_are_events_and_stand_out():
    card = dashboard.Card()
    assert card.took_info(sysinfo(), 0, 10_000) == []  # the first look tells nothing new
    events = card.took_info(sysinfo(uptime=30, last_alert="8100000C"), 20, 10_020)
    kinds = [e["kind"] for e in events]
    assert kinds == ["restart", "guru"]
    assert "memory list" in events[1]["text"]
    shown = {p["kind"] for p in card.row(10_020)["problems"]}
    assert {"restart", "guru"} <= shown
    # the same guru at the next look is no new event
    assert card.took_info(sysinfo(uptime=50, last_alert="8100000C"), 40, 10_040) == []


def test_a_slow_emulator_clock_is_no_restart():
    card = dashboard.Card()
    card.took_info(sysinfo(uptime=1000), 0, 10_000)
    # 600 s passed on the PC, the emulated E clock only counted 350: half speed is no restart
    assert card.took_info(sysinfo(uptime=1350), 600, 10_600) == []


def test_low_memory_is_told_once_until_it_recovers():
    card = dashboard.Card()
    card.took_info(sysinfo(), 0, 0)
    events = card.took_info(sysinfo(chip_free=20000, fast_free=10000), 20, 20)
    assert [e["kind"] for e in events] == ["memory"]
    assert card.took_info(sysinfo(chip_free=20000, fast_free=10000), 40, 40) == []
    problem = next(p for p in card.problems if p["kind"] == "memory")
    assert problem["free"] == 30000


def test_little_chip_ram_alone_stands_out():
    card = dashboard.Card()
    card.took_info(sysinfo(chip_free=10000), 0, 0)
    assert [p.get("chip") for p in card.problems if p["kind"] == "memory"] == [10000]


def test_a_disk_counts_as_full_only_after_it_had_more_free():
    card = dashboard.Card()
    card.took_info(sysinfo(), 0, 0)
    cd = {"name": "CD0", "used": 650 * 2**20, "free": 0, "capacity": 650 * 2**20}
    work = {"name": "Work", "used": 90 * 2**20, "free": 10 * 2**20, "capacity": 100 * 2**20}
    assert card.took_volumes([cd, work]) == []  # a CD is always full; that is no news
    fuller = dict(work, free=500 * 1024, used=100 * 2**20 - 500 * 1024)
    events = card.took_volumes([cd, fuller])
    assert [e["kind"] for e in events] == ["disk"] and "Work" in events[0]["text"]
    assert card.took_volumes([cd, fuller]) == []  # told once
    assert [p["volume"] for p in card.problems if p["kind"] == "disk"] == ["Work"]


def test_offline_is_an_event_once_and_the_reason_is_kept():
    card = dashboard.Card()
    card.took_info(sysinfo(), 0, 0)
    assert card.reachable(True) == []
    events = card.reachable(False, "WHDLoad runs without the OS")
    assert events == [{"kind": "offline", "text": "stopped answering: WHDLoad runs without the OS"}]
    assert card.reachable(False, "WHDLoad runs without the OS") == []
    assert card.problems[0] == {"kind": "offline", "reason": "WHDLoad runs without the OS",
                                "text": "not answering: WHDLoad runs without the OS"}
    assert "info" not in card.asked  # back online: a SYSINFO at once, it may have restarted


def test_hot_pi_and_load_from_the_probes():
    card = dashboard.Card()
    card.took_info(sysinfo(), 0, 0)
    card.took_temp(["emu68=1", "temp=81000", "temp_max=85000", "throttled=0"])
    assert [p["kind"] for p in card.problems] == ["hot"]
    card.took_temp(["emu68=1", "temp=50000", "throttled=50000"])  # under-voltage since boot only
    assert card.problems == []
    card.took_temp(["emu68=1", "temp=50000", "throttled=50002"])  # throttled now
    assert card.problems[0]["throttled"] is True
    card.took_load(["N\t10\t100\t7\t0\t12\t3", "C\t00c01234\t3\tGame"])
    assert card.load == 30.0
    assert dashboard.load_from([]) is None
    assert dashboard.temperature(["emu68=0"]) is None


def test_what_is_asked_when():
    card = dashboard.Card()
    # nobody looks: a SYSINFO now and then, never a picture, the load or the temperature
    assert card.due("info", 0, looked=False, busy=False)
    card.asking("info", 0)
    assert not card.due("info", 100, looked=False, busy=False)
    assert card.due("info", 181, looked=False, busy=False)
    for kind in ("picture", "load", "temp"):
        assert not card.due(kind, 1000, looked=False, busy=False)
    # looked at: every 20 s, the picture as fast as the line carries it
    assert card.due("info", 21, looked=True, busy=False)
    assert card.due("picture", 0, looked=True, busy=False)
    card.pictured(0, 4.0, changed=True)  # four seconds for one picture: a slow line
    assert card.shot == 1
    assert not card.due("picture", 4.0 + 20, looked=True, busy=False)
    assert card.due("picture", 4.0 + 4.0 / dashboard.LINK_SHARE, looked=True, busy=False)
    # someone works on the Amiga: the optional asks wait longer, SYSINFO does not
    card.asking("volumes", 0)
    assert card.due("volumes", 61, looked=True, busy=False)
    assert not card.due("volumes", 61, looked=True, busy=True)


def test_the_pointer_moving_or_the_agent_working_means_busy():
    card = dashboard.Card()
    card.took_info(sysinfo(), 0, 0)
    assert not card.busy(1, None, 1000)
    card.took_info(sysinfo(pointer="40\t40\t640\t256"), 2, 2)
    assert card.busy(3, None, 1000)
    assert not card.busy(3 + dashboard.BUSY_SECONDS, None, 1000)
    assert card.busy(1000, agent_at=990, wall=1000)


def test_order_groups_and_the_notification_switch_are_kept_on_the_pc():
    assert dashboard.prefs() == {"order": [], "groups": {}, "notify": False}
    dashboard.set_prefs({"order": ["b", "a"], "notify": True})
    dashboard.set_prefs({"group": {"id": "a", "name": "  Desk   left "}})
    assert dashboard.prefs() == {"order": ["b", "a"], "groups": {"a": "Desk left"}, "notify": True}
    dashboard.set_prefs({"group": {"id": "a", "name": ""}})
    assert dashboard.prefs()["groups"] == {}
    with pytest.raises(ValueError):
        dashboard.set_prefs({"order": "b,a"})

# ---------------------------------------------------------------- notices


def test_a_notice_is_posted_once_and_read_since_an_id():
    first = notices.post("m1", "job", "job 3 ended", name="A1200", now=1000)
    assert first["name"] == "A1200" and first["kind"] == "job"
    assert notices.post("m1", "job", "job 3 ended", now=1010) is None  # twice in a row: once
    second = notices.post("m1", "copy", "copied Foo\x07\nbar", now=1020)
    assert second["text"] == "copied Foo bar"
    page = notices.since()
    assert [n["id"] for n in page["notices"]] == [first["id"], second["id"]]
    assert page["last"] == second["id"] and page["enabled"] is False
    assert notices.since(first["id"])["notices"][0]["id"] == second["id"]
    assert notices.since(second["id"])["notices"] == []
    with pytest.raises(ValueError):
        notices.post("m1", "nonsense", "x")


def test_settings_per_amiga_with_a_quiet_time_over_midnight():
    assert notices.settings("m1")["kinds"]["guru"] is True
    assert notices.settings("m1")["kinds"]["offline"] is False  # off until asked for
    saved = notices.change("m1", {"kinds": {"job": False}, "quiet_from": "22:00", "quiet_to": "07:00",
                                  "silent": True})
    assert saved["kinds"]["job"] is False and saved["silent"] is True
    assert notices.settings("m2")["kinds"]["job"] is True  # another Amiga keeps its own
    at = lambda h, m: time.mktime((2026, 12, 2, h, m, 0, 0, 0, -1))  # noqa: E731
    assert notices.quiet(saved, at(23, 30)) and notices.quiet(saved, at(6, 59))
    assert not notices.quiet(saved, at(7, 0)) and not notices.quiet(saved, at(12, 0))
    notice = notices.post("m1", "guru", "guru 8000000B")
    told = notices.wanted(notice, at(12, 0))
    assert told["notify"] is True and told["silent"] is True
    assert notices.wanted(notice, at(23, 0))["notify"] is False
    assert notices.wanted(notices.post("m1", "job", "job 1 ended"), at(12, 0))["notify"] is False
    for bad in ({"quiet_from": "25:00"}, {"kinds": {"spam": True}}, "x"):
        with pytest.raises(ValueError):
            notices.change("m1", bad)


def test_the_agent_is_rate_limited_per_amiga():
    for i in range(3):
        assert notices.agent_allowed("m1", now=1000 + i) == 0
        notices.post("m1", "agent", f"step {i}", now=1000 + i)
    wait = notices.agent_allowed("m1", now=1010)
    assert 0 < wait <= 60
    assert notices.agent_allowed("m2", now=1010) == 0
    assert notices.agent_allowed("m1", now=1061) == 0


def test_the_amiga_window_only_when_turned_on_and_understood():
    class Ctl:
        def __init__(self, flag):
            self.flag, self.sent = flag, []

        def sysinfo(self):
            return {"notice": self.flag} if self.flag else {}

        def notice(self, text):
            self.sent.append(text)

    notice = notices.post("m1", "job", "job 2 ended")
    ctl = Ctl("1")
    assert not notices.send_to_amiga(ctl, notice)  # off by default
    notices.change("m1", {"amiga": True})
    assert notices.send_to_amiga(ctl, notice) and ctl.sent == ["job 2 ended"]
    old = Ctl("")
    assert not notices.send_to_amiga(old, notice) and old.sent == []  # an older amigentd
    assert notices.for_amiga(notices.post("m1", "restart", "started again")) == ""


def test_the_notice_file_is_trimmed():
    for i in range(2 * notices.KEEP + 5):
        notices.post("m1", "job", f"job {i} ended", now=float(i * 1000))
    lines = (notices.paths.FOLDER / "notices.jsonl").read_text().splitlines()
    assert len(lines) < 2 * notices.KEEP
    assert json.loads(lines[-1])["text"] == f"job {2 * notices.KEEP + 4} ended"

# ---------------------------------------------------------------- the fleet side


class FakeCommands:
    """A command channel of a fleet entry; 'Dead' never answers."""

    def __init__(self, host, ctl_port=6800, screen_port=6801):
        self.host, self.files, self.info, self.asked = host, {}, {"probe": "1", "emu68": "1"}, []

    def _alive(self):
        if self.host == "Dead":
            raise AmigaError("cannot reach amigentd")

    def exec(self, command, cd=None, timeout=None):
        self._alive()
        return ExecResult(0 if command != "Fail" else 10, f"{self.host}: {command}\n")

    def sysinfo(self):
        self._alive()
        self.asked.append("sysinfo")
        return dict(sysinfo(), **self.info)

    def volumes(self):
        self.asked.append("volumes")
        return [{"name": "DH0:", "used": 1, "free": 5 * 2**20, "capacity": 10 * 2**20, "blocksize": 512}]

    def cpu(self, seconds, every):
        self.asked.append(("cpu", seconds, every))
        return ["N\t10\t100\t5\t0"]

    def emu68_info(self):
        self.asked.append("emu68")
        return ["emu68=1", "temp=52000"]

    def stat(self, path):
        self._alive()
        if path not in self.files:
            raise AmigaError("object not found", 205)
        return {"size": len(self.files[path])}

    def write_file(self, path, data, append=False):
        self._alive()
        self.files[path] = (self.files.get(path, b"") if append else b"") + data

    def checksum(self, path, size=0):
        return zlib.crc32(self.files[path])

    def flush(self, volumes):
        pass

    def close(self):
        pass


def make_fleet(monkeypatch, *names):
    monkeypatch.setattr(fleet, "Commands", FakeCommands)
    return fleet.Fleet([{"name": n, "host": f"10.0.0.{i}"} for i, n in enumerate(names, 1)])


def finished(f, batch, timeout=10):
    deadline = time.monotonic() + timeout
    while not f.batch(batch["id"])["done"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return {r["name"]: r for r in f.batch(batch["id"])["results"]}


def test_a_command_on_several_amigas_has_a_result_each(monkeypatch):
    f = make_fleet(monkeypatch, "A500", "A1200", "Dead")
    results = finished(f, f.start_batch("run", ["0", "1", "2"], command="Version"))
    assert results["A500"]["state"] == "done" and results["A500"]["output"] == "A500: Version\n"
    assert results["Dead"]["state"] == "failed" and "reach" in results["Dead"]["error"]
    only = finished(f, f.start_batch("run", [1], command="Fail"))
    assert list(only) == ["A1200"] and only["A1200"]["rc"] == 10


def test_batches_refuse_what_they_must(monkeypatch):
    f = make_fleet(monkeypatch, "A1200")
    for action, ids, extra in (("run", ["0"], {"command": "a\nb"}), ("restart", ["0"], {}),
                               ("run", [], {"command": "Version"}), ("run", ["7"], {"command": "Version"}),
                               ("format", ["0"], {}), ("file", ["0"], {"data": b"x", "name": ""})):
        with pytest.raises(ValueError):
            f.start_batch(action, ids, **extra)
    monkeypatch.setenv("AMIGENT_READ_ONLY", "1")
    with pytest.raises(ValueError, match="READ_ONLY"):
        f.start_batch("restart", ["0"], confirm=True)


def test_one_file_to_several_amigas_checked_and_not_overwritten(monkeypatch):
    monkeypatch.setattr(fleet, "UPLOAD_CHUNK", 5)
    f = make_fleet(monkeypatch, "A500", "A1200")
    data = b"twelve bytes"
    results = finished(f, f.start_batch("file", ["0", "1"], data=data, folder="RAM:", name="Readme"))
    for name, e in zip(("A500", "A1200"), f.entries):
        assert results[name]["path"] == "RAM:Readme" and e["commands"].files["RAM:Readme"] == data
    again = finished(f, f.start_batch("file", ["0"], data=b"new", folder="RAM:", name="Readme"))
    assert again["A500"]["state"] == "failed" and "there already" in again["A500"]["error"]
    replaced = finished(f, f.start_batch("file", ["0"], data=b"new", folder="RAM:", name="Readme", overwrite=True))
    assert replaced["A500"]["state"] == "done" and f.entries[0]["commands"].files["RAM:Readme"] == b"new"
    told = [n["text"] for n in notices.since()["notices"] if n["kind"] == "copy"]
    assert told and "Readme copied to RAM:Readme" in told[0]


def test_update_runs_setup_for_each_amiga(monkeypatch):
    f = make_fleet(monkeypatch, "A500", "A1200")
    calls = []

    class Done:
        def __init__(self, args):
            self.returncode = 0 if args[3] == "10.0.0.1" else 2
            self.stdout = "amigentd 1.7.0 is running\n" if not self.returncode else ""
            self.stderr = "" if not self.returncode else "no answer"

    def run(args, **kw):
        calls.append(args[1:])
        return Done(args)

    monkeypatch.setattr(fleet.subprocess, "run", run)
    results = finished(f, f.start_batch("update", ["0", "1"]))
    assert sorted(calls) == [["-m", "amigent.setup", "10.0.0.1", "--update"],
                             ["-m", "amigent.setup", "10.0.0.2", "--update"]]
    assert results["A500"]["state"] == "done" and results["A1200"]["error"] == "no answer"
    texts = [n["text"] for n in notices.since()["notices"] if n["kind"] == "update"]
    assert "amigentd updated: amigentd 1.7.0 is running" in texts
    assert "update failed: no answer" in texts


def test_a_card_on_screen_is_asked_more_than_one_nobody_sees(monkeypatch):
    f = make_fleet(monkeypatch, "A500", "A1200")
    shown, hidden = f.entries
    f.look(["0"])
    for e in f.entries:
        e["online"] = True
        f._ask(e, [k for k in ("info", "volumes", "load", "temp")
                   if e["card"].due(k, time.monotonic(), f._looked(e, time.monotonic()) or e is shown, False)])
    assert shown["commands"].asked == ["sysinfo", "volumes", ("cpu", 1, 100), "emu68"]
    assert hidden["commands"].asked == ["sysinfo", "volumes"]
    row = {r["name"]: r for r in f.status()}["A500"]
    assert row["load"] == 50.0 and row["temp"] == 52000 and row["uptime"] == 1000
    assert row["volumes"][0] == {"name": "DH0", "free": 5 * 2**20, "size": 10 * 2**20}


def test_the_fleet_tells_a_restart_as_a_notice(monkeypatch):
    f = make_fleet(monkeypatch, "A1200")
    e = f.entries[0]
    f._ask(e, ["info"])
    e["commands"].info["uptime"] = "5"
    e["card"].asked.clear()
    f._ask(e, ["info"])
    told = notices.since()["notices"]
    assert [(n["kind"], n["name"]) for n in told] == [("restart", "A1200")]


def test_the_agent_line_comes_from_the_journal(monkeypatch):
    from amigent import machines
    a = machines.remember("A1200", "192.0.2.5")
    monkeypatch.setattr(fleet, "Commands", FakeCommands)
    f = fleet.Fleet(machines.load())
    f.diary.add(a["id"], "amiga_job(command='Assign')", now=500.0)
    assert f.status()[0]["agent"] == {"did": "amiga_job(command='Assign')", "at": 500.0, "failed": False}


def test_the_dashboard_over_http(monkeypatch):
    f = make_fleet(monkeypatch, "A500", "A1200")
    base = f.start(0).split("?")[0].rstrip("/")

    def call(path, body=None, token=f.token, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request = urllib.request.Request(f"{base}{path}{'&' if '?' in path else '?'}t={token}", data=data,
                                         method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    assert call("/api/batch", {"action": "run", "ids": ["0"], "command": "Version"}, token="no")[0] == 403
    status, batch = call("/api/batch", {"action": "run", "ids": ["0", "1"], "command": "Version"})
    assert status == 200
    assert {r["name"] for r in finished(f, batch).values()} == {"A500", "A1200"}
    assert call(f"/api/batch/{batch['id']}")[1]["done"] is True
    assert call("/api/batch/nothing")[0] == 404
    assert call("/api/batch", {"action": "restart", "ids": ["0"]})[0] == 400  # not confirmed
    status, sent = call("/api/batch-file?ids=1&folder=RAM:&name=a.txt", raw=b"hello")
    assert status == 200 and finished(f, sent)["A1200"]["path"] == "RAM:a.txt"
    assert call("/api/dashboard", {"order": ["1", "0"]})[1]["order"] == ["1", "0"]
    status, prefs = call("/api/dashboard")
    assert prefs["order"] == ["1", "0"] and set(prefs["notice_settings"]) == {"0", "1"}
    assert call("/api/notice-settings", {"id": "0", "settings": {"quiet_from": "22:00"}})[1]["quiet_from"] == "22:00"
    assert call("/api/notice-settings", {"id": "9", "settings": {}})[0] == 400
    assert call("/api/notice-settings", {"id": "0", "settings": {"quiet_to": "late"}})[0] == 400
    notices.post("0", "guru", "guru 0000000B", name="A500")
    page = call("/api/notices")[1]
    assert page["notices"][-1]["text"] == "guru 0000000B" and call(f"/api/notices?after={page['last']}")[1]["notices"] == []
    status, rows = call("/api/fleet?look=")  # the page is hidden: no card is looked at
    assert status == 200 and not f.look_all and not any(f._looked(e, time.monotonic()) for e in f.entries)
    status, rows = call("/api/fleet?look=1")
    assert status == 200 and not f.look_all
    looked = {e["id"]: f._looked(e, time.monotonic()) for e in f.entries}
    assert looked == {0: False, 1: True}


def test_a_page_that_says_nothing_about_cards_looks_at_all(monkeypatch):
    f = make_fleet(monkeypatch, "A500")
    f.overview_until = time.monotonic() + 40
    assert f._looked(f.entries[0], time.monotonic())
    f.look([])
    assert not f._looked(f.entries[0], time.monotonic())


def test_nobody_looking_lets_the_screen_connection_go(monkeypatch):
    f = make_fleet(monkeypatch, "A500")

    class Screen:
        _sock = object()

        def close(self):
            self._sock = None

    class Viewer:
        clients = ()
        screen = Screen()

        def lock(self):
            return threading.Lock()

    f.entries[0]["viewer"] = Viewer()
    f._let_go(f.entries[0])
    assert Viewer.screen._sock is None


def test_a_picture_counts_only_when_it_changed_and_nobody_is_asked_twice(monkeypatch):
    from PIL import Image

    f = make_fleet(monkeypatch, "A1200")
    e = f.entries[0]
    pictures = [Image.new("RGB", (640, 256), c) for c in ("black", "black", "white")]

    class Screen:
        _sock = None

        def capture(self):
            self._sock = object()  # stays open while the card is looked at: only changed tiles next time
            return pictures.pop(0)

        def close(self):
            self._sock = None

    class Viewer:
        enabled, clients, amiga = True, (), {}
        screen = Screen()

        def lock(self):
            return threading.Lock()

        def read_amiga(self):
            return {"os": "AmigaOS 3.2"}

    e["viewer"], e["online"] = Viewer(), True
    f.look(["0"])
    f.overview_until = time.monotonic() + 40
    shots = []
    for _ in range(3):
        e["card"].picture_at = None
        f._survey(e, looked=True)
        shots.append(e["card"].shot)
    assert shots == [1, 1, 2]
    assert e["preview"].startswith(b"\x89PNG") and e["info"] == {"os": "AmigaOS 3.2"}
    assert Viewer.screen._sock is not None
    f._survey(e, looked=False)  # out of sight: the screen connection goes
    assert Viewer.screen._sock is None
