"""scripts/ab/ab_analyze.py on made-up captures with known answers."""

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "ab"))

import ab_analyze as ab  # noqa: E402

HEAD = "kind,t_ms,counter,valid,response,presses,strip_x,info"


def rows(lines):
    import csv
    import io
    return list(csv.DictReader(io.StringIO("\n".join([HEAD] + lines))))


def cap(t, counter, presses=0, valid=1, response=None, x=100):
    response = response or ("B" if presses % 2 else "R")
    return f"cap,{t},{counter},{valid},{response},{presses},{x},"


def ev(kind, t, info=""):
    return f"{kind},{t},,,,,,{info}"


def test_updates_gaps_and_skips():
    lines = [ev("start", 0)]
    # counter changes at 100, 200, 300, 500, 600 (ticks 1,2,3,5,6: one tick not shown)
    for t, c in [(0, 0), (100, 1), (200, 2), (300, 3), (500, 5), (600, 6)]:
        lines.append(cap(t, c))
    lines.insert(4, cap(250, 9999, valid=0))  # a torn capture is not a change
    lines.append(ev("end", 1000))
    res = ab.analyze(rows(lines))
    assert res["updates_per_s"] == 5.0
    assert res["gap_median_ms"] == 100
    assert res["gap_p95_ms"] == 200
    assert res["gap_max_ms"] == 200
    assert res["skipped_ticks_pct"] == 100 / 6
    assert res["invalid_captures"] == 1


def test_key_latency_and_a_missed_key():
    lines = [ev("start", 0), cap(0, 0, presses=7), ev("key", 100), cap(140, 1, presses=8),
             ev("key", 300), cap(380, 2, presses=9, response="R"),  # count there, colour not yet
             cap(390, 3, presses=9), ev("key", 600), cap(700, 4, presses=9), ev("end", 1000)]
    res = ab.analyze(rows(lines))
    assert res["keys"] == 3
    assert res["keys_missed"] == 1
    assert res["key_median_ms"] == 65
    assert res["key_max_ms"] == 90


def test_press_count_wraps_at_256():
    lines = [ev("start", 0), cap(0, 0, presses=255), ev("key", 10), cap(30, 1, presses=0), ev("end", 100)]
    res = ab.analyze(rows(lines))
    assert res["keys_missed"] == 0
    assert res["key_median_ms"] == 20


def test_drag_and_drop():
    lines = [ev("start", 0), cap(0, 0, x=300), ev("down", 10, "0"),
             ev("move", 20, "2"), cap(50, 1, x=302), ev("move", 40, "4"), cap(90, 2, x=304),
             ev("move", 60, "6"),  # never shown: the client skipped it
             ev("move", 80, "8"), cap(130, 3, x=308), ev("up", 150), cap(200, 4, x=308), ev("end", 300)]
    res = ab.analyze(rows(lines))
    assert res["drag_missed"] == 1
    assert res["drag_median_ms"] == 50
    assert res["drag_p95_ms"] == 50
    assert res["drop_ms"] == 50


def test_colour_patch():
    good = " ".join(f"{c:06X}" for c in ab.PATCH)
    bad = good.replace("123456", "123457").replace("89ABCD", "88AACC")
    res = ab.analyze(rows([ev("start", 0), ev("patch", 1, good), ev("patch", 2, bad), ev("end", 10)]))
    assert res["colour_exact"] == 14
    assert res["colour_max_err"] == 1


def test_traffic_and_amiga_log():
    log = ab.parse_log("abscene scene=text rate=50 seconds=2 mode=500d1300 depth=24 rtg=1 exact=1\n"
                       "# sec ticks late meter\n0 50 1 900\n1 50 3 700\n"
                       "total ticks=100 late=4 presses=0 meter_per_s=800\n")
    lines = [ev("start", 0), ev("net", 0, "1000"), ev("net", 2000, "201000"), ev("end", 2000)]
    res = ab.analyze(rows(lines), log, baseline_meter=1000)
    assert res["traffic_kbs"] == 100
    assert res["amiga_late_pct"] == 4
    assert res["idle_taken_pct"] == 20


def test_table_marks_source_and_limits():
    res = ab.analyze(rows([ev("start", 0), cap(0, 0), cap(500, 1), ev("end", 1000)]))
    out = ab.table([("a", "synthetic", res), ("b", "hardware", res)])
    assert "| source | synthetic | hardware |" in out
    assert "updates/s | 1.0 | 1.0" in out
    assert "16.7 ms" in out
    assert math.isnan(res["key_median_ms"])



def test_first_picture_comes_from_abcap_first(tmp_path):
    path = tmp_path / "amigent181-first-1.csv"
    path.write_text("kind,t_ms,step_ms\nfirst,1834.5,41.0\n")
    res = ab.analyze(ab.read_rows(path))
    assert res["first_ms"] == 1834.5 and res["first_step_ms"] == 41.0
