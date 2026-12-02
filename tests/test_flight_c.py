"""amigentd's flight recorder ring, load judgement and Workbench start message
search (#69, #82), built for the PC with gcc."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    start = code.index("/* ---- flight recorder and Workbench programs: pure pieces")
    end = code.index("/* ---- end of the pure pieces")
    folder = tmp_path_factory.mktemp("flight")
    src = folder / "flight.c"
    src.write_text((ROOT / "tests/c/flight_prelude.h").read_text() + code[start:end] +
                   (ROOT / "tests/c/flight_main.c").read_text(), encoding="latin-1")
    exe = folder / "flight"
    done = subprocess.run(["gcc", "-std=c99", "-Wall", "-Werror", "-Wno-unused-function", "-o", str(exe),
                           str(src)], capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return exe


def run(exe, *args) -> list[str]:
    done = subprocess.run([str(exe), *args], capture_output=True, text=True)
    assert done.returncode == 0
    return done.stdout.splitlines()


def test_the_ring_keeps_the_last_forty(harness):
    assert run(harness, "ring") == ["count 40 first 6 last 45 ms 5", "beyond 1"]


def test_a_task_that_never_waits_and_one_that_starves(harness):
    out = run(harness, "hog")
    flags = int(out[0].split()[1])
    assert flags & 2 and flags & 4 and flags & 8  # LOAD, HOG, STARVE
    assert out[1] == "task Hog 10 100 100"
    assert out[2] == "task Starved 5 0 98"
    assert len(out) == 3  # input.device was barely ready: not kept


def test_a_quiet_window_says_nothing(harness):
    out = run(harness, "quiet")
    assert out[0] == "flags 0"
    assert out[1:] == ["task Workbench 1 3 3", "task ramlib 0 1 1"]


def test_the_highest_priority_runner_is_kept_among_the_busiest(harness):
    out = run(harness, "busy")
    assert out[0] == "flags 0"
    names = [line.split()[1] for line in out[1:]]
    assert len(names) == 5 and names[0] == "t7" and names[1:] == ["t6", "t5", "t4", "t3"]


def test_memory_that_falls_fast(harness):
    out = run(harness, "memdrop")
    assert out == ["flags 16", "flags 0"]


def test_finer_sampling_after_something_odd(harness):
    # one LOAD window alone is no reason; two in a row are; six calm windows end it
    assert run(harness, "fine") == ["001111110011"]


def test_slots_run_out_cleanly(harness):
    assert run(harness, "slots") == ["full at 64 again 0"]


@pytest.mark.parametrize("case,found", [("0", "13002"), ("1", "0"), ("2", "0"), ("3", "0")])
def test_workbench_start_message_on_the_stack(harness, case, found):
    assert run(harness, "wb", case) == [f"found {found}"]
