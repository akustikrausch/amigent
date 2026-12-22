"""scripts/regress.py: text and debug checks on an amigentd without the hooks."""
import importlib.util
import sys
import types
from pathlib import Path

spec = importlib.util.spec_from_file_location("regress", Path(__file__).parent.parent / "scripts" / "regress.py")
regress = importlib.util.module_from_spec(spec)
spec.loader.exec_module(regress)


def run_for(info, hooks=False):
    ctl = types.SimpleNamespace(sysinfo=lambda: info)
    server = types.SimpleNamespace(session=types.SimpleNamespace(ctl=ctl))
    return regress.Run(server, types.SimpleNamespace(hooks=hooks, only=None))


def test_copy_without_text_hooks_skips_with_reason():
    run = run_for({"text": "0", "debug": "0"})
    for name in ("screen_text", "monitor_text", "paint", "wait", "debug"):
        why = run.without_hooks(name)
        assert why.startswith("skip: this amigentd has no ")
        assert "second copy" in why


def test_daemon_with_hooks_runs_the_checks():
    run = run_for({"text": "1", "debug": "1"})
    assert all(run.without_hooks(n) == "" for n in ("screen_text", "paint", "debug"))


def test_hooks_flag_keeps_the_failure():
    run = run_for({"text": "0", "debug": "0"}, hooks=True)
    assert run.without_hooks("screen_text") == ""


def test_other_checks_untouched():
    run = run_for({"text": "0", "debug": "0"})
    assert run.without_hooks("files") == ""


def test_unknown_flag_does_not_skip():
    run = run_for({})
    assert run.without_hooks("screen_text") == ""


def test_skip_is_reported_as_skip():
    run = run_for({"text": "0"})
    run.results = []
    why = run.without_hooks("wait")
    run.check("wait", lambda: why)
    assert run.results[0][0] == "SKIP"


def test_paint_clears_an_old_log_first():
    """A log from an earlier run made paint read the screen before anything was drawn."""
    calls, log = [], {"text": "paint 4 ms 10 cells 80\n"}

    def exec_(cmd):
        calls.append(cmd)
        if "Delete" in cmd and "paint-test.log" in cmd:
            log["text"] = ""
        return "rc=0\n"

    def read_text(path):
        assert path == "RAM:paint-test.log"
        return log["text"]

    def start(cmd):
        calls.append("start")
        raise RuntimeError("stop here")

    s = types.SimpleNamespace(amiga_exec=exec_, amiga_read_text=read_text, amiga_start=start,
                              _with_ctl=lambda f: f(), amiga_task=lambda *a, **k: "")
    ctl = types.SimpleNamespace(sysinfo=lambda: {"text": "1", "proto": "9"})
    run = regress.Run(types.SimpleNamespace(session=types.SimpleNamespace(ctl=ctl)),
                      types.SimpleNamespace(hooks=False, only=None, paint="RAM:paint-test 10 8"))
    run.s = s
    run._new = lambda: True
    try:
        run.paint()
    except RuntimeError:
        pass
    delete = next(i for i, c in enumerate(calls) if "Delete" in c)
    assert delete < calls.index("start")


if "pytest" not in sys.modules:  # pragma: no cover
    raise SystemExit("run with pytest")
