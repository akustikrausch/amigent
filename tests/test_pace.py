"""#80: speed limits paced on the PC, with a fake clock and fake channels."""

import json
import zlib

import pytest

from amigent import files, pace
from amigent.channel import AmigaChannel
from amigent.pack import Policy
from fakeamiga import FakeAmiga


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.slept = 0.0
        self.hooks = []

    def now(self):
        return self.t

    def wall(self):
        return 1_700_000_000.0 + self.t

    def sleep(self, seconds):
        self.t += seconds
        self.slept += seconds
        for hook in list(self.hooks):
            hook(self)


@pytest.fixture
def board(tmp_path):
    return pace.Board(tmp_path / "transfers")


def pacer(limit, board, clock, line=100.0, signals=None, **kw):
    return pace.Pacer("A1200", limit, line, clock=clock, board_=board,
                      signals_=signals or pace.Signals(), **kw)


def test_parse_limits():
    assert pace.parse("full") == pace.FULL and pace.parse("fast") == pace.FULL
    assert pace.parse("Polite") == pace.POLITE
    assert pace.parse("50") == pace.Limit("kbs", 50) == pace.parse("50 KB/s")
    assert pace.parse("25%") == pace.Limit("share", 0.25)
    for bad in ("0%", "150%", "1", "fast please"):
        with pytest.raises(ValueError):
            pace.parse(bad)
    assert pace.parse("25%").text() == "25%" and pace.parse("50").text() == "50 KB/s"


def test_default_is_polite_on_slow_lines(monkeypatch):
    monkeypatch.delenv("AMIGENT_SPEED", raising=False)
    assert pace.default("A1200", 17.0) == pace.POLITE
    assert pace.default("A1200", 20000.0) == pace.FULL
    monkeypatch.setenv("AMIGENT_SPEED", "30")
    assert pace.default("A1200", 17.0) == pace.Limit("kbs", 30)


def test_fixed_rate_and_share(board):
    clock = FakeClock()
    p = pacer(pace.Limit("kbs", 4), board, clock)
    for _ in range(10):
        p.take(4096)
    assert clock.slept == pytest.approx(10.0, abs=0.01)
    clock = FakeClock()
    p = pacer(pace.Limit("share", 0.5), board, clock, line=8.0)
    for _ in range(8):
        p.take(4096)
    assert clock.slept == pytest.approx(8.0, abs=0.01)  # 4 KB/s of an 8 KB/s line
    clock = FakeClock()
    p = pacer(pace.FULL, board, clock)
    p.take(10 << 20)
    assert clock.slept == 0


def test_polite_gives_way_and_comes_back(board):
    clock = FakeClock()
    signals = pace.Signals()
    p = pacer(pace.POLITE, board, clock, line=100.0, signals=signals)
    assert p.rate() is None  # nobody there: the whole line
    signals.note_screen("A1200", at=clock.wall())
    assert p.rate() == pytest.approx(25 * 1024)
    clock.t += pace.SCREEN_FRESH + 0.1  # the screen request is over
    assert p.rate() == pytest.approx(25 * 1024)  # waits a moment before it speeds up
    clock.t += pace.QUIET_AFTER + 1
    assert 25 * 1024 < p.rate() < 100 * 1024
    clock.t += 10
    assert p.rate() is None


def test_polite_halves_while_answers_stay_slow(board):
    clock = FakeClock()
    p = pacer(pace.POLITE, board, clock, line=100.0)
    board.note("A1200", active=True, rtt=40, wall=clock.wall())
    assert p.rate() == pytest.approx(25 * 1024) and p.reason == "screen"
    clock.t += 1
    board.note("A1200", active=True, rtt=900, wall=clock.wall())
    board._cache.clear()
    assert p.rate() == pytest.approx(12.5 * 1024) and p.reason == "slow"
    clock.t += 1.1
    assert p.rate() == pytest.approx(6.25 * 1024)
    for _ in range(10):
        clock.t += 1.1
        board.note("A1200", active=True, rtt=900, wall=clock.wall())
        board._cache.clear()
        p.rate()
    assert p.rate() == pytest.approx(5 * 1024)  # never below the floor


def test_remote_desktop_note_counts_only_while_fresh(board):
    clock = FakeClock()
    p = pacer(pace.POLITE, board, clock)
    board.note("A1200", active=True, wall=clock.wall())
    assert p.rate() is not None
    clock.t += pace.BEAT_FRESH + 1
    board._cache.clear()
    p.rate()  # quiet from here on
    clock.t += pace.QUIET_AFTER + 30
    assert p.rate() is None


def test_controls_pause_and_change_limit(board):
    clock = FakeClock()
    p = pacer(pace.Limit("kbs", 10), board, clock, label="x", total=100)
    p.take(4096)
    shown = board.transfers("A1200", wall=clock.wall())
    assert [s["id"] for s in shown] == [p.id] and shown[0]["limit"] == "10 KB/s"
    board.control(p.id, paused=True)
    resumed = []

    def resume(c):
        if c.slept > 5 and not resumed:
            board.control(p.id, paused=False, limit="full")
            resumed.append(c.t)

    clock.hooks.append(resume)
    before = clock.slept
    p.gate()
    assert resumed and clock.slept - before >= 4.5  # it waited while paused
    assert p.limit == pace.FULL
    with pytest.raises(ValueError):
        board.control(p.id, limit="warp")
    with pytest.raises(ValueError):
        board.control("../x", paused=True)
    p.finish()
    assert board.transfers("A1200", wall=clock.wall()) == []


def test_stale_copies_disappear(board, tmp_path):
    clock = FakeClock()
    p = pacer(pace.FULL, board, clock)
    p.take(1)
    assert board.transfers("A1200", wall=clock.wall() + pace.TRANSFER_FRESH + 1) == []
    assert not list((tmp_path / "transfers").glob("copy-*"))


@pytest.fixture
def amiga():
    fake = FakeAmiga()
    yield fake
    fake.close()


def test_put_counts_wire_bytes_after_packing(amiga, tmp_path, board):
    ch = AmigaChannel("127.0.0.1", amiga.port, timeout=5, key="")
    ch.connect()
    ch.protocol = 5  # packs writes as amigentd 1.3.0 would take them
    ch.policy = Policy("t", "127.0.0.1", mode="fast", path=tmp_path / "link.json")
    ch.policy.rates = {"inflate": 5000}  # replies stay unpacked: the fake can't pack
    src = tmp_path / "big.txt"
    raw = b"hello amiga " * 20000  # 240 KB that pack well
    src.write_bytes(raw)
    clock = FakeClock()
    p = pacer(pace.Limit("kbs", 8), board, clock)
    files.put(ch, src, "RAM:big.txt", pacer=p)
    packed = len(zlib.compress(raw, 6))
    assert p.wire < len(raw) // 10 and p.wire >= packed - 64
    assert clock.slept == pytest.approx(p.wire / 8192, rel=0.05)
    assert ch.pacer is None  # only for the copy
    assert p.done == len(raw) and p.files_done == 1


def test_get_paces_what_comes_in(amiga, tmp_path, board):
    amiga.files["Work:g/a"] = b"a" * 40000
    amiga.files["Work:g/b"] = b"b" * 24000
    amiga.dirs.add("Work:g")
    ch = AmigaChannel("127.0.0.1", amiga.port, timeout=5, key="")
    clock = FakeClock()
    p = pacer(pace.Limit("kbs", 16), board, clock, direction="get")
    files.get(ch, "Work:g", tmp_path / "g", pacer=p)
    assert (tmp_path / "g" / "a").read_bytes() == b"a" * 40000
    assert p.wire >= 64000
    assert clock.slept >= 64000 / 16384 * 0.95
    state = json.loads(json.dumps(p.describe()))
    assert state["direction"] == "get" and state["files_done"] == 2


def test_pause_falls_between_requests(amiga, tmp_path, board):
    src = tmp_path / "t"
    for i in range(3):
        (src / f"f{i}").parent.mkdir(parents=True, exist_ok=True)
        (src / f"f{i}").write_bytes(bytes([i]) * 5000)
    ch = AmigaChannel("127.0.0.1", amiga.port, timeout=5, key="")
    clock = FakeClock()
    p = pacer(pace.FULL, board, clock)
    gates = []
    real_gate = p.gate
    p.gate = lambda: (gates.append(p.wire), real_gate())
    files.put(ch, src, "RAM:t", pacer=p)
    assert len(gates) == 3  # one per WRITE, before its first byte
    assert all(amiga.files[f"RAM:t/f{i}"] == bytes([i]) * 5000 for i in range(3))
