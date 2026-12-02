"""amiga_benchmark on the PC: reading amigent-bench's lines, keeping runs, naming drops,
machines side by side, the limit in words. The outputs below are written in the format
amigent-bench.c prints (its header comment), with numbers of the size such machines give."""

from __future__ import annotations

import json

import pytest

from amigent import benchmark, install, server
from amigent.client import ExecResult
from amigent.errors import AmigaError

A1200 = """BENCH\t1\t68020
SYSTEM\t68030\t68882\t40.68\t40\tAGA\t1843200\t66584576
CACHE\t1\t00002111\t1\t1\t0
SCREEN\t0\t00039004\t640\t256\t8\t70\t16
TIMER\t709379
DEF\tcpu_int\tloops/s of a fixed C loop of 16 integer operations
R\tcpu_int\tloops/s\t1250000\t1240000\t1262000\t3\t1875000\t1500
DEF\tfpu\tloops/s of 4 FPU operations
R\tfpu\tloops/s\t180000\t179000\t181000\t3\t270000\t1500
INFO\tchip\tbuffer 131072 bytes at $00031000
R\tchip_read\tB/s\t7340032\t7300000\t7390000\t3\t11010048\t1500
R\tchip_write\tB/s\t6291456\t6200000\t6300000\t3\t9437184\t1500
R\tchip_copy\tB/s\t3670016\t3600000\t3700000\t3\t5505024\t1500
INFO\tfast\tbuffer 1048576 bytes at $40000000
R\tfast_read\tB/s\t41943040\t41000000\t42000000\t3\t62914560\t1500
R\tfast_write\tB/s\t31457280\t31000000\t31500000\t3\t47185920\t1500
R\tfast_copy\tB/s\t20971520\t20900000\t21000000\t3\t31457280\t1500
VOLUME\tWork\tscsi.device\t0\t65024\t7ffffffe\t1\t300000000\t512
INFO\tdisk\tfile of 4194304 bytes in Read/Write calls of 65536 bytes
R\tdisk_write\tB/s\t2097152\t2000000\t2150000\t3\t4194304\t1500
R\tdisk_read\tB/s\t2621440\t2600000\t2650000\t3\t4194304\t1500
R\tdisk_raw\tB/s\t2831155\t2800000\t2850000\t3\t2600000\t1500
DEF\tgfx_blit\tBltBitMap of 640 x 256 x 4 planes between two Chip RAM bitmaps
R\tgfx_blit\tB/s\t1887436\t1880000\t1890000\t3\t2867200\t1500
R\tgfx_screen_copy\tB/s\t1782579\t1780000\t1790000\t3\t2703360\t1500
SKIP\trtg\tno cybergraphics.library (no graphics card software)
WARN\tdma\tthe front screen's bitplanes take every Chip RAM cycle on their lines
DONE\t52
"""

A500 = """BENCH\t1\t68000
SYSTEM\t68000\tnone\t40.63\t40\tECS\t420000\t0
CACHE\t0\t00000000\t0\t0\t0
SCREEN\t0\t00008000\t640\t256\t2\t70\t4
TIMER\t709379
R\tcpu_int\tloops/s\t52000\t51800\t52100\t3\t78000\t1500
SKIP\tfpu\tno FPU
R\tchip_read\tB/s\t2621440\t2600000\t2630000\t3\t3932160\t1500
R\tchip_write\tB/s\t2097152\t2090000\t2100000\t3\t3145728\t1500
R\tchip_copy\tB/s\t1572864\t1570000\t1580000\t3\t2359296\t1500
SKIP\tfast\tno Fast RAM free
VOLUME\tRAM Disk\t-\t0\t0\tffffffff\t0\t200000\t512
SKIP\tdisk\tless than 1.5 MB free in the folder
DONE\t31
"""

EMU68 = """BENCH\t1\t68020
SYSTEM\t68040\tinternal\t47.115\t47\tAGA\t1800000\t900000000
CACHE\t1\t80008101\t1\t1\t1
SCREEN\t1\t50021000\t1920\t1080\t8\t0\t0
TIMER\t709379
R\tcpu_int\tloops/s\t60000000\t59000000\t61000000\t3\t90000000\t1500
R\tfast_read\tB/s\t1610612736\t1600000000\t1620000000\t3\t2147483647\t1300
R\tfast_write\tB/s\t1073741824\t1070000000\t1080000000\t3\t1610612736\t1500
R\tchip_read\tB/s\t4194304\t4190000\t4200000\t3\t6291456\t1500
R\trtg_write\tB/s\t104857600\t100000000\t105000000\t3\t157286400\t1500
R\trtg_read\tB/s\t20971520\t20000000\t21000000\t3\t31457280\t1500
DONE\t40
"""


def test_parse_reads_every_kind_of_line():
    p = benchmark.parse(A1200)
    assert p["build"] == "68020" and p["format"] == 1
    assert p["system"]["cpu"] == 68030 and p["system"]["chipset"] == "AGA"
    assert p["cache"]["instruction"] and p["cache"]["data"] and not p["cache"]["copyback"]
    assert p["screen"]["fetch_load"] == 16 and not p["screen"]["rtg"]
    assert p["volume"]["device"] == "scsi.device" and p["volume"]["max_transfer"] == 65024
    assert p["results"]["chip_read"]["median"] == 7340032
    assert p["skipped"]["rtg"].startswith("no cybergraphics")
    assert p["warnings"][0][0] == "dma"
    assert p["done"] == 52 and not p["broken"]
    assert benchmark.parse(A500)["volume"]["device"] == ""


def test_parse_skips_garbage_and_knows_a_break():
    p = benchmark.parse("R\tcpu_int\tloops/s\tlots\nnoise\nBREAK\n[job 3 ended with rc 5]\n")
    assert p["results"] == {} and p["broken"]
    assert benchmark.parse("ERROR\tneeds OS 2.04\n")["error"] == "needs OS 2.04"


def test_values_are_in_real_units():
    p = benchmark.parse(A1200)["results"]
    assert benchmark.value("chip_read", p["chip_read"]) == (7.0, "MB/s")
    v, unit = benchmark.value("cpu_int", p["cpu_int"])
    assert unit == "M int ops/s" and v == pytest.approx(20.0)  # 1.25 M loops of 16
    assert benchmark.value("fpu", p["fpu"]) == (pytest.approx(0.72), "M FPU ops/s")
    assert benchmark.spread(p["chip_read"]) == pytest.approx(90000 / 7340032)


def test_the_limits_in_words():
    a1200 = benchmark.record(benchmark.parse(A1200), date="2026-12-01 10:00:00", machine="amiga-1",
                             name="A1200", config={}, installs=[], idle=98.0, folder="Work:", raw=True)
    why = " ".join(benchmark.explain(a1200))
    assert "Fast RAM reads 6 times faster than Chip RAM" in why
    assert "takes Chip RAM cycles" in why
    assert "caps at MaxTransfer: 65024 bytes" in why and "split into 2 requests" in why
    assert "drive and its driver are the limit" in why
    a500 = benchmark.record(benchmark.parse(A500), date="2026-12-01 10:00:00", machine="amiga-2",
                            name="A500", config={}, installs=[], idle=99.0, folder="T:", raw=False)
    why = " ".join(benchmark.explain(a500))
    assert "No Fast RAM" in why and "RAM disk" in why and "No FPU" in why
    emu = benchmark.record(benchmark.parse(EMU68), date="2026-12-01 10:00:00", machine="amiga-3",
                           name="PiStorm", config={}, installs=[], idle=99.0, folder="T:", raw=False)
    why = " ".join(benchmark.explain(emu))
    assert "Writing to the graphics card is the limit" in why
    assert "Reading back from the card is slow" in why
    assert "384 times faster" in why


def test_a_drop_after_an_installation_is_named():
    before = benchmark.parse(A1200)
    after = benchmark.parse(A1200.replace("R\tfast_read\tB/s\t41943040\t41000000\t42000000",
                                          "R\tfast_read\tB/s\t20971520\t20900000\t21000000")
                            .replace("CACHE\t1\t00002111\t1\t1\t0", "CACHE\t1\t00000001\t1\t0\t0"))
    r0 = benchmark.record(before, date="2026-12-01 10:00:00", machine="m", name="A1200",
                          config=benchmark.configuration(before), installs=[], idle=99, folder="Work:", raw=False)
    r1 = benchmark.record(after, date="2026-12-02 10:00:00", machine="m", name="A1200",
                          config=benchmark.configuration(after), installs=["cachecop"], idle=99,
                          folder="Work:", raw=False)
    moved = benchmark.changes(r0, r1)
    assert [m["part"] for m in moved] == ["fast_read"]
    text = "\n".join(benchmark.describe_changes(r0, r1))
    assert "Fast RAM read dropped 50 %: 40.0 -> 20.0 MB/s" in text
    assert "changed caches: I+D -> I" in text
    assert "installed cachecop" in text


def test_noise_within_the_spread_is_no_change():
    before = benchmark.parse(A1200)
    after = benchmark.parse(A1200.replace("R\tchip_read\tB/s\t7340032", "R\tchip_read\tB/s\t6900000"))
    r0 = {"results": before["results"], "build": "68020", "config": {}}
    r1 = {"results": after["results"], "build": "68020", "config": {}, "date": "x"}
    assert benchmark.changes(r0, r1) == []
    assert "nothing moved" in "\n".join(benchmark.describe_changes(r0, r1))


def test_cpu_loops_of_another_build_are_not_compared():
    a = benchmark.parse(A1200)
    b = benchmark.parse(A1200.replace("BENCH\t1\t68020", "BENCH\t1\t68000")
                        .replace("R\tcpu_int\tloops/s\t1250000", "R\tcpu_int\tloops/s\t600000"))
    r0 = {"results": a["results"], "build": "68020", "config": {}}
    r1 = {"results": b["results"], "build": "68000", "config": {}}
    assert benchmark.changes(r0, r1) == []
    assert "not compared" in "\n".join(benchmark.describe_changes(r0, r1))


def test_installed_between_takes_installations_of_that_span():
    recs = [install.Record("old", "SYS:amigent", [], started="2026-11-01 09:00:00", done=True),
            install.Record("cachecop", "SYS:amigent", [], started="2026-12-01 12:00:00", done=True),
            install.Record("half", "SYS:amigent", [], started="2026-12-01 13:00:00"),
            install.Record("later", "SYS:amigent", [], started="2026-12-03 13:00:00", done=True)]
    assert benchmark.installed_between(recs, "2026-12-01 10:00:00", "2026-12-02 10:00:00") == \
        ["cachecop", "half (not finished)"]


def test_history_keeps_runs_in_order(tmp_path):
    for date in ("2026-12-02 10:00:00", "2026-12-01 10:00:00"):
        benchmark.save(tmp_path, benchmark.record(benchmark.parse(A1200), date=date, machine="m", name="A1200",
                                                  config={}, installs=[], idle=99, folder="T:", raw=False))
    (tmp_path / "pending-7.json").write_text("{}")
    runs = benchmark.history(tmp_path)
    assert [r["date"] for r in runs] == ["2026-12-01 10:00:00", "2026-12-02 10:00:00"]
    text = benchmark.describe_history(runs)
    assert "chip_read 7.0" in text and text.count("2026-12-0") == 2


def test_side_by_side_with_a_reference():
    a = benchmark.values_of({"results": benchmark.parse(A1200)["results"]})
    b = benchmark.values_of({"results": benchmark.parse(A500)["results"]})
    ref = benchmark.reference_values({"chip_read": 7.1, "fast_read": 38.0, "note": "text is ignored"})
    text = benchmark.side_by_side([("A1200", a), ("A500", b), ("A4000/040", ref)])
    row = next(line for line in text.splitlines() if line.startswith("Chip RAM read"))
    assert "7.00" in row and "2.50" in row and "7.10" in row and row.endswith("MB/s")
    assert "A500: cpu_int 0.04x" in text
    assert "fast_read 0.95x" in text


def test_parts_are_checked():
    assert benchmark.check_parts("") == "cpu,fpu,chip,fast,disk,gfx,rtg,net"
    assert benchmark.check_parts("Chip, fast chip") == "chip,fast"
    with pytest.raises(ValueError, match="network"):
        benchmark.check_parts("cpu,network")


def test_idle_from_the_cpu_sampling():
    assert benchmark.idle_percent(["N\t200\t10\t190\t0", "C\t00001000\t10\tWorkbench"]) == 95.0
    assert benchmark.idle_percent(["nothing"]) is None


# ---- the tool, with a pretend Amiga

class Ctl:
    def __init__(self, idle=196, sysinfo=None):
        self.files, self.commands = {}, []
        self.idle = idle
        self.info = sysinfo if sysinfo is not None else {"attn_flags": "0x0007"}

    def read_file(self, path):
        if path not in self.files:
            raise AmigaError("object not found", code=205)
        return self.files[path]

    def write_file(self, path, data):
        self.files[path] = data

    def cpu(self, seconds, every_ms=10):
        return [f"N\t200\t10\t{self.idle}\t0", "C\t00002000\t4\tbusy one"]

    def sysinfo(self):
        return self.info

    def stat(self, path):
        return {"type": "dir", "name": path}

    def delete(self, path):
        self.files.pop(path, None)

    def exec(self, command, cd=None, timeout=None):
        self.commands.append(command)
        return ExecResult(0, "")


@pytest.fixture
def amiga(monkeypatch, tmp_path):
    import amigent.paths as paths
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "amigent-bench").write_bytes(b"\0\0\3\363bench000")
    (tmp_path / "bin" / "amigent-bench.020").write_bytes(b"\0\0\3\363bench020")
    monkeypatch.setattr(paths, "AMIGA", tmp_path)
    monkeypatch.setattr(server, "_with_ctl", lambda f: f())
    monkeypatch.setattr(server, "_system_facts", lambda: {"os": "AmigaOS 3.2", "processor": "68030, 68882"})
    jobs = {"outputs": [A1200], "commands": []}

    def start(command, title=""):
        jobs["commands"].append(command)
        return len(jobs["commands"])

    monkeypatch.setattr(server, "_start_job", start)
    monkeypatch.setattr(server, "_wait_job", lambda n, wait: jobs["outputs"].pop(0) if jobs["outputs"] else None)
    ctl = Ctl()
    monkeypatch.setattr(server._session(), "ctl", ctl)
    monkeypatch.setattr(benchmark, "measure_network", lambda *a, **k: (dict(NET), {}))
    return ctl, jobs


def test_the_tool_copies_the_68020_build_runs_keeps_and_compares(amiga):
    ctl, jobs = amiga
    first = server.amiga_benchmark(folder="Work:", seconds=2, runs=5)
    assert ctl.files == {"T:amigent-bench.020": b"\0\0\3\363bench020"}
    assert jobs["commands"] == ['T:amigent-bench.020 PARTS cpu,fpu,chip,fast,disk,gfx,rtg FOLDER "Work:" '
                                'MS 2000 RUNS 5']
    assert "network to PC" in first and "17.0 KB/s" in first
    assert "The network is the limit" in first
    assert "Chip RAM read" in first and "7.00 MB/s" in first
    assert "First run kept" in first and "kept in" in first
    assert "idle 98 %" in first
    # a second run, slower Fast RAM after an installation
    folder = server._bench_folder()
    previous = benchmark.history(folder)[0]["date"]
    install.save(server._amiga(), install.Record("cachecop", "SYS:amigent", [],
                                                 started="2099-01-01 00:00:00", done=True))
    slower = A1200.replace("R\tfast_read\tB/s\t41943040\t41000000\t42000000",
                           "R\tfast_read\tB/s\t20971520\t20900000\t21000000")
    jobs["outputs"].append(slower)
    import amigent.benchmark as bm
    real_now = bm.now
    bm.now = lambda: "2099-01-02 00:00:00"
    try:
        second = server.amiga_benchmark(folder="Work:")
    finally:
        bm.now = real_now
    assert previous < "2099"
    assert "Fast RAM read dropped 50 %" in second and "installed cachecop" in second
    assert len(benchmark.history(folder)) == 2
    assert "pending" not in " ".join(p.name for p in folder.glob("*.json"))
    hist = server.amiga_benchmark(action="history")
    assert hist.count("installed since") == 1
    kept = server.amiga_benchmark(action="keep", name="my A1200")
    assert "my A1200" in kept
    ref = json.loads((server._benchmarks() / "reference.json").read_text())
    assert ref["my A1200"]["fast_read"] == 20.0
    compared = server.amiga_benchmark(action="compare", others="my A1200, nowhere")
    assert "my A1200" in compared and "not found: nowhere" in compared


def test_the_tool_refuses_a_busy_amiga(amiga):
    ctl, jobs = amiga
    ctl.idle = 100  # 50 % idle
    text = server.amiga_benchmark()
    assert text.startswith("not started") and "busy one" in text
    assert jobs["commands"] == []
    server.amiga_benchmark(force=True)
    assert len(jobs["commands"]) == 1


def test_a_68000_gets_the_68000_build(amiga):
    ctl, jobs = amiga
    ctl.info = {"attn_flags": "0x0000"}
    server.amiga_benchmark(parts="cpu")
    assert list(ctl.files) == ["T:amigent-bench"]
    assert jobs["commands"][0].startswith("T:amigent-bench PARTS cpu ")


def test_raw_needs_permission_and_not_read_only(amiga, monkeypatch):
    ctl, jobs = amiga
    with pytest.raises(AmigaError, match="ALLOWDISKS"):
        server.amiga_benchmark(parts="disk", raw=True)
    ctl.info = {"attn_flags": "0x0007", "disks": "1"}
    with pytest.raises(AmigaError, match="add disk"):
        server.amiga_benchmark(parts="cpu", raw=True)
    monkeypatch.setenv("AMIGENT_READ_ONLY", "1")
    with pytest.raises(AmigaError, match="read-only"):
        server.amiga_benchmark(parts="disk", raw=True)
    monkeypatch.delenv("AMIGENT_READ_ONLY")
    server.amiga_benchmark(parts="disk", raw=True, folder="DH1:")
    assert jobs["commands"][-1].endswith(" RAW")


def test_a_long_run_is_collected_later(amiga):
    ctl, jobs = amiga
    jobs["outputs"] = [None]
    jobs["outputs"].clear()
    text = server.amiga_benchmark()
    assert "action='collect', job=1" in text
    jobs["outputs"].append(A1200)
    text = server.amiga_benchmark(action="collect", job=1)
    assert "kept in" in text


def test_a_broken_run_is_not_kept(amiga):
    ctl, jobs = amiga
    jobs["outputs"] = [A1200.replace("DONE\t52\n", "BREAK\n")]
    text = server.amiga_benchmark()
    assert "not kept" in text
    assert benchmark.history(server._bench_folder()) == []


def test_bad_arguments(amiga):
    with pytest.raises(AmigaError, match="unknown part"):
        server.amiga_benchmark(parts="sound")
    with pytest.raises(AmigaError, match="plain Amiga path"):
        server.amiga_benchmark(folder='T:" RAW')
    with pytest.raises(AmigaError, match="action must be"):
        server.amiga_benchmark(action="jump")


def test_without_the_helper_it_says_how_to_build_it(amiga, tmp_path):
    for name in ("amigent-bench", "amigent-bench.020"):
        (tmp_path / "bin" / name).unlink()
    with pytest.raises(AmigaError, match="amigent-bench.c"):
        server.amiga_benchmark()


# ---- the network, measured from the PC

NET = {
    "net_up": {"unit": "B/s", "median": 15360, "min": 15000, "max": 15500, "runs": 3, "work": 24576, "ms": 1600},
    "net_down": {"unit": "B/s", "median": 17408, "min": 17000, "max": 17600, "runs": 3, "work": 24576, "ms": 1400},
    "net_up_packed": {"unit": "B/s", "median": 30720, "min": 30000, "max": 31000, "runs": 3, "work": 49152, "ms": 1600},
    "net_down_packed": {"unit": "B/s", "median": 40960, "min": 40000, "max": 41000, "runs": 3, "work": 49152, "ms": 1200},
    "net_rtt": {"unit": "us", "median": 42000, "min": 41000, "max": 44000, "runs": 3, "work": 10, "ms": 420},
}


class Line:
    """A pretend link: bytes per second each way, a fixed delay per command, a clock it moves."""

    def __init__(self, up_bps, down_bps, delay, pack_factor=1.0):
        self.t = 0.0
        self.up_bps, self.down_bps, self.delay = up_bps, down_bps, delay
        self.factor, self.packed, self.file = pack_factor, False, b""
        self.sizes = []

    def clock(self):
        return self.t

    def up(self, data):
        self.sizes.append(len(data))
        self.t += self.delay + len(data) / self.factor ** self.packed / self.up_bps
        self.file = data

    def down(self):
        self.t += self.delay + len(self.file) / self.factor ** self.packed / self.down_bps
        return self.file

    def rtt(self):
        self.t += self.delay

    def packing(self, on):
        self.packed = on
        return True


def test_network_measures_both_ways_packed_and_the_round_trip():
    line = Line(15360, 17408, 0.04, pack_factor=3.0)
    results, skipped = benchmark.measure_network(line.up, line.down, line.rtt, line.packing,
                                                 seconds=1.5, runs=3, clock=line.clock)
    assert skipped == {}
    up, down = results["net_up"], results["net_down"]
    assert 14000 < up["median"] < 15360 and 16000 < down["median"] < 17408  # the delay costs a little
    assert 1.2 < up["work"] / 15360 < 1.8  # calibrated to about 1.5 s a transfer
    assert results["net_down_packed"]["median"] > 2.5 * down["median"]
    assert results["net_rtt"]["unit"] == "us" and results["net_rtt"]["median"] == 40000
    assert max(line.sizes) <= benchmark.NET_MAX


def test_network_skips_packing_where_the_link_cannot():
    line = Line(1_000_000, 1_000_000, 0.001)
    results, skipped = benchmark.measure_network(line.up, line.down, line.rtt, lambda on: not on,
                                                 seconds=0.5, runs=2, clock=line.clock)
    assert "net_up" in results and "net_up_packed" not in results
    assert "does not pack" in skipped["net_packed"]


def test_a_changed_test_file_is_an_error():
    line = Line(1_000_000, 1_000_000, 0.001)
    with pytest.raises(ValueError, match="came back different"):
        benchmark.measure_network(line.up, lambda: b"x", line.rtt, line.packing, seconds=0.5, runs=1,
                                  clock=line.clock)


def test_the_payload_packs_like_text():
    import zlib
    data = benchmark.net_payload(65536)
    assert len(data) == 65536 and data == benchmark.net_payload(65536)
    assert 2 < len(data) / len(zlib.compress(data, 6)) < 12


def test_network_words_and_a_slower_round_trip():
    rec = {"results": dict(NET), "warnings": [], "skipped": {}}
    why = " ".join(benchmark.explain(rec))
    assert "The line carries 17.0 KB/s to the PC and 15.0 KB/s to the Amiga" in why
    assert "Packing helps on this line" in why
    assert "Each command waits 42.0 ms" in why
    slow = dict(NET, net_down_packed={**NET["net_down_packed"], "median": 8000})
    assert "Packing slows transfers" in " ".join(benchmark.explain({"results": slow}))
    later = dict(NET, net_rtt={**NET["net_rtt"], "median": 84000, "min": 83000, "max": 85000})
    text = "\n".join(benchmark.describe_changes({"results": NET, "build": "x", "config": {"address": "a"}},
                                               {"results": later, "build": "x", "config": {"address": "b"}}))
    assert "command round trip got slower 100 %: 42.0 -> 84.0 ms" in text
    assert "changed address: a -> b" in text


def test_the_network_alone_needs_no_helper(amiga, tmp_path):
    ctl, jobs = amiga
    for name in ("amigent-bench", "amigent-bench.020"):
        (tmp_path / "bin" / name).unlink()
    text = server.amiga_benchmark(parts="net")
    assert jobs["commands"] == [] and ctl.files == {}
    assert "network to Amiga" in text and "kept in" in text
    kept = benchmark.history(server._bench_folder())[0]
    assert kept["results"]["net_rtt"]["median"] == 42000 and "address" in kept["config"]


def test_bench_network_switches_packing_and_puts_it_back(monkeypatch):
    monkeypatch.setattr(server, "_with_ctl", lambda f: f())

    class Policy:
        mode = "auto"
        rates = {"deflate_fast": 3_000_000, "inflate": 2_000_000}

    seen = []

    class PackCtl(Ctl):
        protocol = 6
        policy = Policy()

        def write_file(self, path, data):
            seen.append(self.policy.mode)
            super().write_file(path, data)

    ctl = PackCtl()
    monkeypatch.setattr(benchmark, "NET_MAX", 65536)
    results, skipped = server._bench_network(ctl, 0.2, 1)
    assert set(seen) == {"off", "fast"} and ctl.policy.mode == "auto"
    assert benchmark.NET_FILE not in ctl.files  # removed afterwards
    assert "net_down_packed" in results and not skipped
    ctl.protocol = 3
    _, skipped = server._bench_network(ctl, 0.2, 1)
    assert "net_packed" in skipped
