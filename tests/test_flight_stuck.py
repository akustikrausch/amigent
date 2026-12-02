"""1.7.0: the flight recorder (#69), what hangs (#70) and Workbench programs in LOADED (#82)."""

import struct

import pytest

from amigent import channel, flight, hangs, memory, server
from amigent.channel import AmigaChannel
from amigent.errors import AmigaError

from fakeamiga import FakeAmiga

# ---- #82: Workbench programs with their hunks

WB_LINES = [
    # task, command, hunk, start, size, how, task address, from, seconds, early
    "H\tClock\tClock\t0\t00100000\t4096\twb\t0a000100\tWorkbench:\t300\t0",
    "H\tClock\tClock\t1\t00200000\t512\twb\t0a000100\tWorkbench:\t300\t0",
    "H\tClock\tClock\t0\t00300000\t4096\twb\t0a000200\tWork:\t12\t0",
    "H\tShell Process\tC:Dir\t0\t00400000\t2048\tcli\t0a000300\tWorkbench:\t5\t1",
]


def test_a_workbench_program_is_listed_with_where_it_came_from():
    loaded = memory.parse(WB_LINES)
    assert loaded.hunks[0].how == "wb" and loaded.hunks[0].task_address == 0x0A000100
    text = memory.listing(loaded, "programs", "clock")
    assert "started from Workbench (Workbench:), running for 5 min" in text
    assert "started from Workbench (Work:), running for 12 s" in text
    assert "running already when amigentd first looked" in memory.listing(loaded, "programs", "dir")
    assert len(memory.programs(loaded)) == 3  # two Clocks stay apart by their task


def test_old_hunk_lines_still_read():
    loaded = memory.parse(["H\tProTracker\tPT41\t0\t00100000\t4096"])
    assert loaded.hunks[0].how == "" and loaded.hunks[0].started() == ""
    assert "task ProTracker" in memory.listing(loaded, "programs")


def test_a_hunk_by_task_address_for_a_workbench_program():
    loaded = memory.parse(WB_LINES)
    task = memory.TaskInfo(0x0A000200, "Clock", "", "process", 0, "wait", 4096, 100, 0, 0)
    assert memory.find_hunk(loaded, "Clock", 0, task=task).start == 0x300000
    with pytest.raises(ValueError, match="2 running programs match"):
        memory.find_hunk(loaded, "Clock", 0)


def test_amiga_memory_reads_a_workbench_programs_hunk(monkeypatch):
    loaded = memory.parse(WB_LINES)
    tasks = memory.parse_tasks(["T\t0a000200\tClock\t\tprocess\t0\twait\t4096\t100\t0\t0"])
    monkeypatch.setattr(server, "_loaded", lambda: loaded)
    monkeypatch.setattr(server, "_tasks", lambda: tasks)
    asked = []

    def ctl(fn):
        asked.append(1)
        return bytes(range(16))
    monkeypatch.setattr(server, "_with_ctl", ctl)
    fn = getattr(server.amiga_memory, "fn", server.amiga_memory)
    out = fn(task="$0A000200", hunk=0, offset="$10", size=16)
    assert out.startswith("$00300010") and asked
    where = getattr(server.amiga_where, "fn", server.amiga_where)
    assert "Clock hunk 0 +$10" in where("$00300010")


# ---- #69: the flight recorder

FLIGHT = [
    "X\t600000\t1543000000\t10\t100\t1\t3\tT:amigent-flight\t5",
    "B\tR\t1542990000\t400000",
    "B\tS\t7\t390000\t1542989990\t0\t100\t100\t95\t3\t1000000\t50000000\t40000000\t2\tWorkbench Screen\tShell\tread S:x\ttimer 9\t",
    "S\t1\t580000\t1542999980\t0\t100\t100\t96\t2\t1000000\t50000000\t40000000\t1\tWorkbench Screen\tShell\tsysinfo\ttimer 9,trackdisk 2\t",
    "T\t1\t0a000100\t1\t3\t3\tw\t00001000\tWorkbench",
    "S\t2\t590000\t1542999990\t14\t100\t100\t0\t5\t1000000\t50000000\t40000000\t0\tWorkbench Screen\tGame\t\t\t",
    "T\t2\t0a000500\t10\t100\t100\tr\t00000000\tHog",
    "T\t2\t0a000600\t5\t0\t98\tr\t00000000\tStarved",
    "S\t3\t600000\t1543000000\t112\t100\t100\t0\t2500\t1000000\t1000000\t500000\t0\tWorkbench Screen\tGame\t\t\tDF0 40 s",
]


def test_flight_in_words():
    data = flight.parse(FLIGHT)
    assert data["head"]["seconds"] == 10 and len(data["snaps"]) == 3 and len(data["before"]) == 1
    text = flight.describe(data)
    assert "Hog at priority 10 ran without waiting (100 %)" in text
    assert "Starved at 5 got no time though ready 98 % of it" in text
    assert "nothing at priority 30 got the CPU for 2.5 s" in text
    assert "file system DF0 had left a request untouched for 40 s" in text
    assert "free memory fell" in text
    assert "Before amigentd started" in text and "calm" in text


def test_the_pc_keeps_each_snapshot_once(tmp_path, monkeypatch):
    monkeypatch.setattr(flight.paths, "FOLDER", tmp_path)
    data = flight.parse(FLIGHT)
    assert flight.store("A1200", data["snaps"]) == 3
    assert flight.store("A1200", data["snaps"]) == 0
    assert [s["seq"] for s in flight.stored("A1200")] == [1, 2, 3]
    assert flight.newest_seq("A1200", data["head"]) == 3


def test_amiga_flight_shows_the_pc_copy_when_the_amiga_is_away(tmp_path, monkeypatch):
    monkeypatch.setattr(flight.paths, "FOLDER", tmp_path)
    monkeypatch.setattr(server, "_amiga_name", lambda: "A1200")
    flight.store("A1200", flight.parse(FLIGHT)["snaps"])

    def gone(fn):
        raise AmigaError("cannot reach amigentd")
    monkeypatch.setattr(server, "_with_ctl", gone)
    fn = getattr(server.amiga_flight, "fn", server.amiga_flight)
    text = fn()
    assert text.startswith("The Amiga does not answer") and "Hog at priority 10" in text


def test_amiga_flight_stores_what_it_read(tmp_path, monkeypatch):
    monkeypatch.setattr(flight.paths, "FOLDER", tmp_path)
    monkeypatch.setattr(server, "_amiga_name", lambda: "A1200")
    monkeypatch.setattr(server, "_with_ctl", lambda fn: FLIGHT)
    fn = getattr(server.amiga_flight, "fn", server.amiga_flight)
    assert "a snapshot every 10 s" in fn(5)
    assert len(flight.stored("A1200")) == 3


# ---- #70: what hangs

STUCK = [
    "N\t123456\t20\t2\t1\t0",
    "C\t0\t1\t5000\t56\t0",
    "C\t1\t0\t0\t22\t0",
    "F\t1\thung\t45000\t0a00f000\tLock DF0:Games/x",
    "H\tDF0\t00c00000\t00c00100\tDF0\twait\t10\t00000100\t2\t42000",
    "P\tDF0\t00d00000\t8\t00000000\t00e00000\t000003ed\t0a000700\tCopy",
    "P\tDF0\t00d00100\t82\t00f00000\t00a00000\t00008000\t0a000800\tWorkbench",
    "H\tDH0\t00c10000\t00c10100\tDH0\twait\t10\t00000100\t0\t0",
]

SCREEN = [
    "I\t300\t0\t100\t1000",
    "W\t0a100000\t100\t50\t320\t80\ta\tSystem Request",
    "L\t0a100000\t110\t60\t200\t8\tPlease insert volume Games",
    "L\t0a100000\t110\t70\t200\t8\tin any drive",
    "L\t0a100000\t110\t110\t60\t8\tRetry",
    "W\t0a200000\t0\t0\t640\t200\t\tShell",
]


def test_stuck_in_words():
    text = hangs.describe(hangs.parse(STUCK), hangs.requesters(SCREEN))
    assert "File system DF0: has left a request untouched for 42 s; 2 waiting" in text
    assert "Lock for Copy ($0A000700)" in text and "Read for Workbench" in text
    assert "Lock DF0:Games/x has had no answer for 45 s" in text
    assert 'Requester on the screen: "System Request": Please insert volume Games / in any drive / Retry' in text
    assert "amiga_restart" in text and "DH0" not in text


def test_nothing_hangs():
    text = hangs.describe(hangs.parse(["N\t1\t20\t0\t1\t0", "H\tDH0\t1\t2\tDH0\twait\t10\t0\t0\t0"]), [])
    assert text.startswith("Nothing hangs") and "no requester is open" in text


def test_status_says_a_hang_in_one_line():
    assert hangs.status_line({"hung": "0"}) == ""
    line = hangs.status_line({"hung": "1", "hung_secs": "65", "hung_what": "Lock DF0:x"})
    assert line == "1 thing(s) hang on the Amiga; the oldest: Lock DF0:x for 65 s. amiga_stuck tells more."


class V17(FakeAmiga):
    def __init__(self):
        super().__init__()
        self.protocol = 6
        self.info.update(flight="1", stuck="1", loaded="1")
        self.flight_since = []

    def _channel(self, rd, cmd, arg, x, y, w, h):
        if cmd == 55:
            rd.read(x)
            self.flight_since.append(w << 16 | h)
            return self.text("\n".join(FLIGHT) + "\n")
        if cmd == 56:
            rd.read(x)
            return self.text("\n".join(STUCK) + "\n")
        if cmd == 32:
            return self.text("\n".join(SCREEN) + "\n")
        if cmd == 24:
            rd.read(x)
            return self.fail("timeout: Lock DF0:x - no answer from the file system in time; "
                             "it is left to a helper", 2)
        return super()._channel(rd, cmd, arg, x, y, w, h)


@pytest.fixture
def amiga():
    fake = V17()
    yield fake
    fake.close()


def test_channel_asks_flight_and_stuck(amiga):
    ch = AmigaChannel("127.0.0.1", amiga.port, timeout=5, key="")
    try:
        assert ch.flight(0x12345)[0].startswith("X\t")
        assert amiga.flight_since == [0x12345]
        assert ch.stuck()[0].startswith("N\t")
        with pytest.raises(AmigaError, match="amiga_stuck shows what hangs") as e:
            ch.list_dir("DF0:")
        assert e.value.code == 2
    finally:
        ch.close()


def test_an_older_amigentd_is_told(amiga):
    amiga.info.pop("flight")
    ch = AmigaChannel("127.0.0.1", amiga.port, timeout=5, key="")
    try:
        with pytest.raises(AmigaError, match="amigentd 1.7.0"):
            ch.flight()
    finally:
        ch.close()


def test_flight_and_stuck_are_read_only_commands():
    assert channel.read_only_allows(6, channel.FLIGHT) and channel.read_only_allows(6, channel.STUCK)
    assert not channel.read_only_allows(5, channel.FLIGHT)
    assert {"amiga_flight", "amiga_stuck"} <= server.READ_ONLY_TOOLS


def test_amiga_stuck_asks_on_a_connection_of_its_own(amiga, monkeypatch):
    class Ctl:
        def _channel(self):
            return AmigaChannel("127.0.0.1", amiga.port, timeout=5, key="")
    monkeypatch.setattr(server._session(), "ctl", Ctl())
    monkeypatch.setattr(server, "_amiga_name", lambda: "A1200")
    fn = getattr(server.amiga_stuck, "fn", server.amiga_stuck)
    text = fn()
    assert "File system DF0" in text and "Please insert volume Games" in text
    assert amiga.counts.get(56) == 1 and amiga.counts.get(20) == 1


def test_amiga_status_pulls_the_flight_recorder_now_and_then(tmp_path, monkeypatch):
    monkeypatch.setattr(flight.paths, "FOLDER", tmp_path)
    monkeypatch.setattr(server, "_amiga_name", lambda: "A1200")
    monkeypatch.setattr(server, "_session", lambda: type("S", (), {"host": "a1200-test", "ctl": None})())
    server._flight_pulled.pop("a1200-test", None)
    calls = []

    def ctl(fn):
        calls.append(1)
        return FLIGHT
    monkeypatch.setattr(server, "_with_ctl", ctl)
    server._flight_pull({"flight": "1"})
    server._flight_pull({"flight": "1"})  # too soon: not again
    assert len(calls) == 1 and len(flight.stored("A1200")) == 3
    assert server._flight_pulled["a1200-test"][2] == 3
    server._flight_pull({})  # an older amigentd: nothing asked
    assert len(calls) == 1


def test_the_problem_report_has_the_flight_recorder(tmp_path, monkeypatch):
    from amigent import report
    monkeypatch.setattr(flight.paths, "FOLDER", tmp_path)
    assert report.SECTIONS["Before the freeze"] is flight.before_the_freeze
    assert "no flight recorder snapshots" in flight.before_the_freeze("A1200")
    flight.store("A1200", flight.parse(FLIGHT)["snaps"])
    assert "Hog at priority 10 ran without waiting" in flight.before_the_freeze("A1200")
