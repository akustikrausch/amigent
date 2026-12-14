"""The TLS pump creates its SSL object on its own task, and the listener
keeps the shared context until that call has returned.

The harness compiles those functions out of amigentd.c and runs them on the
host. It is not an AmiSSL handshake and it does not contact an Amiga.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DAEMON = ROOT / "src/native/amiga/daemon/amigentd.c"
HARNESS = ROOT / "tests" / "c" / "tls_pump_harness.c"
START = "#define TLS_FILE "
END = "/* ---- start"


def extract() -> str:
    text = DAEMON.read_text(encoding="utf-8")
    at = text.index(START)
    return text[at:text.index(END, at)]


def test_ssl_is_created_on_the_pump_and_the_context_stays_while_pinned():
    text = DAEMON.read_text(encoding="utf-8")
    accept = text[text.index("static void tls_accept"):text.index("static void AMIGENT_SAVEDS tls_main")]
    pump = text[text.index("static void AMIGENT_SAVEDS pump_main"):text.index("static SSL_CTX *load_tls")]
    reload = text[text.index("static void AMIGENT_SAVEDS tls_main"):text.index("static void stop_tls")]
    assert "SSL_new(" not in accept
    assert "SSL_free(" not in accept
    assert pump.index("InitAmiSSL") < pump.index("SSL_new") < pump.index("SSL_free")
    assert pump.index("SSL_free") < pump.index("CleanupAmiSSL")
    assert "ctx_pins--" in pump and pump.count("ctx_pins--") == 3
    assert "ctx_pins++" in accept and "ctx_pins--" in accept
    free_at = reload.index("SSL_CTX_free(ctx)")
    guard = reload.rindex("ctx_pins", 0, free_at)
    assert "if (!n &&" in reload[guard:free_at]


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if sys.platform == "win32":
        pytest.skip("the harness needs POSIX threads and select")
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    folder = tmp_path_factory.mktemp("tls-pump")
    (folder / "tls_extract.inc").write_text(extract(), encoding="utf-8")
    exe = folder / "tls-pump"
    done = subprocess.run(
        ["gcc", "-O1", "-Wall", "-Wextra", "-Wno-unused-parameter", "-pthread",
         "-I", str(folder), "-o", str(exe), str(HARNESS)],
        capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-4000:])
    if sys.platform == "linux":  # gcc on a Mac is clang, which warns about other things
        assert done.stderr == ""
    return exe


def test_sequential_and_overlapping_pumps_keep_task_local_ssl(harness):
    done = subprocess.run([str(harness)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stdout + done.stderr
    got = dict(line.split("=", 1) for line in done.stdout.splitlines())
    assert got["faults"] == "0"
    assert got["listener_ssl_new"] == "0"
    assert got["same_task"] == "1"
    assert got["sequential"] == "2"
    assert got["overlap_held"] == "1"
    assert got["ctx_survived"] == "1"
    assert got["proc_fail_recovered"] == "1"
    assert got["library_fail_recovered"] == "1"
    assert got["pins"] == "0"
    assert got["pumps"] == "0"
    assert got["lives"] == "4"
