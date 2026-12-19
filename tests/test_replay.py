"""The replay of a hang (1.9.0): simulated pictures and events, with gaps. No Amiga."""

import json
import re
import shutil
import subprocess
import time
import types
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest
from PIL import Image

from amigent import amigentd, blackbox, replay, trail, turns
from amigent.viewer import Viewer

WEB = Path(__file__).resolve().parents[1] / "src" / "amigent" / "web"
START = time.mktime((2026, 12, 14, 14, 2, 10, 0, 0, -1))


class Amiga:
    """A clock, a screen and whether it answers; step() is one look of the watchdog."""

    def __init__(self, host="A1200", keep=30, events=True):
        self.t, self.colour, self.state = START, 0, "up"
        self.trail = trail.Trail(clock=lambda: self.t)
        self.dog = blackbox.Watchdog(host, self.grab, every=2, keep=keep, silent=20, clock=lambda: self.t,
                                     power=None, events=self.trail.snapshot if events else None)

    def grab(self):
        if self.state == "down":
            raise OSError("timed out")
        return None if self.state == "blind" else Image.new("RGB", (64, 48), (self.colour, 0, 0))

    def run(self, seconds, state="up"):
        self.state = state
        for _ in range(seconds // 2):
            self.dog.step()
            self.t += 2

    def record(self):
        self.run(24, "down")
        assert len(self.dog.records) == 1
        return self.dog.records[0]


def holds(kind=None, name="", held=0, off=False):
    turn = turns.Turn(name, kind, 50, 60, held, "secret reason") if kind else None
    return turns.Report(turn=turn, hands_off=off)


def at(seconds):
    return pytest.approx(START + seconds, abs=0.02)


def test_a_whole_recording_tells_the_change_the_click_the_control_and_the_silence():
    amiga = Amiga()
    amiga.trail.control(holds())
    amiga.run(10)
    amiga.trail.control(holds("A", "Claude on SECRET-PC", held=3))
    amiga.run(10)
    amiga.trail.confirm(amiga.trail.press())  # at 20
    amiga.colour = 200
    amiga.run(10)  # pictures at 20 to 28, the first of them new
    where = amiga.record()
    got = replay.load("A1200", where.name)
    assert [f["at"] for f in got["frames"]] == [at(s) for s in range(0, 30, 2)]
    assert got["exact"] and got["details"] and got["gaps"] == [] and got["undated"] == 0
    assert got["change"] == {"state": "known", "after": at(18), "at": at(20)}
    assert got["clicks"] == {"state": "known", "items": [{"at": at(20), "confirmed": True}]}
    assert got["control"]["items"] == [{"at": at(7), "after": at(7), "from": "-", "to": "A"}]
    assert got["silence"]["last_answer"] == at(28) and got["silence"]["asked"] == at(30)
    assert got["silence"]["noticed"] == at(48) and got["silence"]["back"] is None
    amiga.run(2)
    assert replay.load("A1200", where.name)["silence"]["back"] == at(54)
    kept = (where / "info.json").read_text()
    assert "SECRET" not in kept and "secret reason" not in kept  # kinds and times only


@pytest.mark.parametrize("state, why", [("down", "no_answer"), ("blind", "no_picture")])
def test_a_gap_is_shown_with_its_reason(state, why):
    amiga = Amiga()
    amiga.run(10)
    amiga.run(12, state)  # shorter than a hang
    amiga.run(10)
    got = replay.load("A1200", amiga.record().name)
    assert got["gaps"] == [{"from": at(8), "to": at(22), "why": why}]
    assert len(got["frames"]) == 10


def test_answers_without_a_picture_at_the_end_are_a_gap_before_the_silence():
    amiga = Amiga()
    amiga.run(10)
    amiga.run(10, "blind")
    got = replay.load("A1200", amiga.record().name)
    assert got["gaps"] == [{"from": at(8), "to": at(18), "why": "no_picture"}]
    assert got["silence"]["last_answer"] == at(18)


def test_one_late_picture_is_no_gap():
    amiga = Amiga()
    amiga.run(10)
    amiga.t += 2
    amiga.run(10)
    assert replay.load("A1200", amiga.record().name)["gaps"] == []


def old_record(ident="20261209-000021", **info):
    """As 1.8.0 wrote it: names with a clock, no date, no events."""
    where = blackbox.folder("A1200") / ident
    where.mkdir(parents=True)
    names = []
    for i, (clock, colour) in enumerate([("235956", 1), ("235958", 2), ("000000", 2), ("000012", 2)]):
        names.append(f"{i:02d}-{clock}.jpg")
        (where / names[-1]).write_bytes(blackbox.jpeg(Image.new("RGB", (32, 32), (colour * 100, 0, 0))))
    values = {"last_answer": "2026-12-09 00:00:12", "noticed": "2026-12-09 00:00:33", "pictures": names, **info}
    (where / "info.json").write_text(json.dumps(values))
    return where


def test_a_recording_of_1_8_plays_past_midnight_and_invents_nothing():
    where = old_record()
    got = replay.load("A1200", where.name)
    midnight = time.mktime((2026, 12, 9, 0, 0, 0, 0, 0, -1))
    assert [f["at"] - midnight for f in got["frames"]] == [-4, -2, 0, 12]
    assert not got["exact"]
    assert got["gaps"] == [{"from": midnight, "to": midnight + 12, "why": "unknown"}]
    assert got["change"] == {"state": "known", "after": midnight - 4, "at": midnight - 2}
    assert got["clicks"] == got["control"] == {"state": "unrecorded"}
    assert got["silence"]["asked"] is None


def test_nothing_changed_and_too_few_pictures_are_two_answers():
    still = Amiga("still")
    still.run(10)
    assert replay.load("still", still.record().name)["change"] == {"state": "none", "since": at(0)}
    one = Amiga("one", keep=1)
    one.run(10)
    assert replay.load("one", one.record().name)["change"] == {"state": "unknown"}


def test_a_recording_without_pictures_keeps_its_times():
    amiga = Amiga()
    amiga.run(4, "blind")
    got = replay.load("A1200", amiga.record().name)
    assert got["frames"] == [] and got["gaps"] == [] and got["change"] == {"state": "unknown"}
    assert got["silence"]["last_answer"] == at(2)


def test_no_click_unknown_control_and_unasked_control_differ():
    amiga = Amiga()
    amiga.run(4)
    got = replay.load("A1200", amiga.record().name)
    assert got["clicks"] == {"state": "none", "since": at(0)}
    assert got["control"] == {"state": "unknown"}
    log = trail.Trail(clock=lambda: START)
    log.control(holds())
    assert replay._control(log.snapshot()) == {"state": "none", "since": START}


def test_damaged_and_missing_files_are_told():
    where = old_record()
    (where / "02-000000.jpg").unlink()
    got = replay.load("A1200", where.name)
    assert [f["missing"] for f in got["frames"]] == [False, False, True, False]
    (where / "info.json").write_text("{half")
    got = replay.load("A1200", where.name)
    assert not got["details"] and len(got["frames"]) == 3 and got["silence"]["last_answer"] is None
    assert got["clicks"] == {"state": "unrecorded"}
    for junk in ({"pictures": 5, "times": "x", "misses": 3, "events": []}, {"misses": [[1], None, ["a", 1]], "events": {
            "clicks": [7, {"at": "x"}], "control": [None, {"at": 5, "from": "evil", "to": "A"}], "control_known": True}}):
        (where / "info.json").write_text(json.dumps(junk))
        got = replay.load("A1200", where.name)
        assert not got["clicks"].get("items") and not got["control"].get("items")


# ---- what is noted


def test_changes_of_control_are_dated_or_lie_between_two_answers():
    now = [100.0]
    log = trail.Trail(clock=lambda: now[0])
    log.control(holds("P", "Remote desktop", held=30))  # a turn tells since when; who had it before is open
    now[0] = 110.0
    log.control(holds("P", "Remote desktop", held=40))  # the same turn: no change
    now[0] = 120.0
    log.control(holds())
    now[0] = 130.0
    log.control(holds("A", "one", held=4))
    now[0] = 140.0
    log.control(holds("A", "two", held=1))  # another agent
    now[0] = 150.0
    log.control(holds("A", "two", held=11, off=True))
    assert [(c["after"], c["at"], c["from"], c["to"]) for c in log.snapshot()["control"]] == [
        (70, 70, "", "P"), (110, 120, "P", "-"), (126, 126, "-", "A"), (139, 139, "A", "A"), (140, 150, "A", "H")]


def test_only_the_last_confirmed_click_and_a_later_open_one_are_kept():
    now = [1.0]
    log = trail.Trail(clock=lambda: now[0])
    for _ in range(30):
        log.confirm(log.press())
        now[0] += 1
    log.press()
    refused = log.press()
    log.drop(refused)
    assert log.snapshot()["clicks"] == [{"at": 30.0, "confirmed": True}, {"at": 31.0, "confirmed": False}]


def test_the_screen_connection_notes_presses_and_nothing_of_the_keys(monkeypatch):
    monkeypatch.setattr(trail, "_trails", {})
    screen = amigentd.Amigentd("test-amiga")
    sent = []
    monkeypatch.setattr(screen, "_ok", lambda *a: sent.append(a))
    screen.button("left", True)
    screen.button("left", False)
    screen.rawkey(0x20, True)
    screen.char("s")
    log = trail.of(screen.host)
    assert len(log.presses) == 1 and log.presses[0]["confirmed"]
    assert set(log.presses[0]) == {"at", "confirmed"}

    def refuse(*a):
        raise turns.TurnRefused("busy: no", 3)

    monkeypatch.setattr(screen, "_ok", refuse)
    with pytest.raises(turns.TurnRefused):
        screen.button("right", True)
    assert len(log.presses) == 1  # it never happened on the Amiga

    def gone(*a):
        raise OSError("timed out")

    monkeypatch.setattr(screen, "_ok", gone)
    with pytest.raises(OSError):
        screen.button("middle", True)
    assert [p["confirmed"] for p in log.presses] == [True, False]


def test_the_remote_desktop_s_pipeline_notes_presses_with_their_answers(monkeypatch):
    monkeypatch.setattr(trail, "_trails", {})
    sock = types.SimpleNamespace(settimeout=lambda t: None)
    pipe = amigentd.Pipeline(types.SimpleNamespace(_sock=sock, host="pipe", timeout=1))
    for mask in (1, 0, 1, 3):
        pipe.command(amigentd.CMD_BUTTON, mask)
    pipe.command(amigentd.CMD_CHAR, 0, ord("s"))
    log = trail.of("pipe")
    assert len(log.presses) == 3  # letting go and keys are none
    pipe.inbuf += b"\0\0\3"  # press, release, a press that was refused; the last is open
    pipe._parse()
    assert [p["confirmed"] for p in log.presses] == [True, False]


# ---- the viewer


def test_the_viewer_serves_recordings_of_its_own_amiga_only():
    where = old_record()
    (where.parent / "20261209-000021" / "secret.txt").write_text("no")
    viewer = Viewer("A1200")
    viewer.feed.run = lambda: None
    base = viewer.start(0)
    root, token = base.split("/?t=")

    def get(path, **q):
        query = "".join(f"&{k}={v}" for k, v in q.items())
        with urlopen(f"{root}{path}?t={token}{query}", timeout=5) as reply:
            return reply.headers["Content-Type"], reply.read()

    try:
        listed = json.loads(get("/api/replays")[1])["recordings"]
        assert [(r["id"], r["pictures"], r["back"]) for r in listed] == [(where.name, 4, None)]
        assert len(json.loads(get("/api/replay", id=where.name)[1])["frames"]) == 4
        kind, data = get("/api/replay/picture", id=where.name, name="00-235956.jpg")
        assert kind == "image/jpeg" and data == (where / "00-235956.jpg").read_bytes()
        for path, q in (("/api/replay", {"id": ".."}), ("/api/replay", {"id": "20200101-000000"}),
                        ("/api/replay/picture", {"id": where.name, "name": "info.json"}),
                        ("/api/replay/picture", {"id": where.name, "name": "../20261209-000021/00-235956.jpg"}),
                        ("/api/replay/picture", {"id": where.name, "name": "77-235956.jpg"})):
            with pytest.raises(HTTPError) as refused:
                get(path, **q)
            assert refused.value.code == 404
        with pytest.raises(HTTPError) as refused:
            urlopen(f"{root}/api/replays?t=wrong", timeout=5)
        assert refused.value.code == 403
    finally:
        viewer.httpd.shutdown()
        viewer.httpd.server_close()
        viewer.enabled = False


def test_the_page_has_every_text_in_every_language():
    script = (WEB / "replay.js").read_text(encoding="utf-8")
    used = set(re.findall(r"\breplay_[a-z_]*[a-z]\b", script + (WEB / "index.html").read_text(encoding="utf-8")))
    used |= {f"replay_gap_{why}" for why in ("unknown", "no_answer", "no_picture")}
    english = json.loads((WEB / "locales" / "en.json").read_text(encoding="utf-8"))
    for path in sorted((WEB / "locales").glob("*.json")):
        texts = json.loads(path.read_text(encoding="utf-8"))
        assert used <= set(texts), path.name
        for key in used:
            assert sorted(re.findall(r"\{\w+\}", texts[key])) == sorted(re.findall(r"\{\w+\}", english[key])), (path.name, key)


def node(script):
    program = shutil.which("node")
    if not program:
        pytest.skip("node is not installed")
    head = f"const r = require({json.dumps(str(WEB / 'replay.js'))}); const a = require('assert');\n"
    done = subprocess.run([program, "-e", head + script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_timeline_keeps_the_pictures_wide_next_to_long_gaps():
    node("""
    const rec = { frames: [0, 2, 4, 604, 606, 608, 610].map((s) => ({ at: 1000 + s })),
      gaps: [{ from: 1004, to: 1604 }], silence: { last_answer: 1610, noticed: 2210 },
      change: { state: "known", at: 1606 }, clicks: { items: [{ at: 900 }, { at: 1612 }] }, control: {} };
    const x = r.makeAxis(rec);
    a.deepStrictEqual(x.parts.map((p) => [p.kind, p.x0, p.x1]),
      [["pictures", 0, 4], ["gap", 4, 10], ["pictures", 10, 16], ["silence", 16, 22]]);
    for (const t of [1000, 1003, 1304, 1604, 1609, 1610, 1900, 2210]) a(Math.abs(x.toTime(x.toX(t)) - t) < 1e-6, String(t));
    // the click before the first picture gets no marker; the one in the silence does
    a.deepStrictEqual(r.marksOf(rec, x).map((m) => m.kind), ["change", "silence", "click"]);
    a.strictEqual(r.frameAt(rec.frames, 1300), 2);
    a.strictEqual(r.frameAt(rec.frames, 999), -1);
    """)


def test_the_timeline_of_a_recording_without_pictures_or_times():
    node("""
    const none = { change: {}, clicks: {}, control: {}, gaps: [], frames: [] };
    const x = r.makeAxis({ ...none, silence: { last_answer: 100, noticed: 121 } });
    a.deepStrictEqual(x.parts.map((p) => p.kind), ["silence"]);
    a.strictEqual(x.start, 100);
    const y = r.makeAxis({ ...none, silence: { last_answer: null, noticed: null } });
    a.strictEqual(y.length, 0); a.strictEqual(y.toTime(0), 0); a.strictEqual(y.partAt(0), null);
    const z = r.makeAxis({ ...none, frames: [{ at: 50 }], silence: { last_answer: null, noticed: 60 } });
    a.strictEqual(z.last, 50); a.strictEqual(z.toTime(z.length), 60);
    """)


def test_markers_next_to_each_other_do_not_cover_each_other():
    node("""
    a.deepStrictEqual(r.spread([10, 12, 50], 100, 15), [10, 25, 50]);
    a.deepStrictEqual(r.spread([98, 99, 100], 100, 15), [70, 85, 100]);
    """)


@pytest.mark.parametrize("state, why", [("down", "no_answer"), ("blind", "no_picture")])
def test_two_pictures_do_not_hide_recorded_misses(state, why):
    amiga = Amiga()
    amiga.run(2)
    amiga.run(12, state)
    amiga.run(2)
    where = amiga.record()
    viewer = Viewer("A1200")
    viewer.feed.run = lambda: None
    root, token = viewer.start(0).split("/?t=")
    try:
        with urlopen(f"{root}/api/replay?t={token}&id={where.name}", timeout=5) as reply:
            assert json.load(reply)["gaps"] == [{"from": at(0), "to": at(14), "why": why}]
    finally:
        viewer.httpd.shutdown()
        viewer.httpd.server_close()
        viewer.enabled = False
