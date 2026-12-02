"""#75: a copy is previewed without changing anything, then carried out exactly."""

import os
import time

import pytest

from amigent import copyplan, pace
from amigent.channel import AmigaChannel
from amigent.errors import AmigaError
from fakeamiga import FakeAmiga


@pytest.fixture
def amiga():
    fake = FakeAmiga()
    fake.protocol = 5
    fake.info["readfrom"] = "1"
    fake.volume_lines = ["Work:\t1000\t50000\t51000\t512"]
    yield fake
    fake.close()


def channel(port):
    return AmigaChannel("127.0.0.1", port, timeout=5, key="")


def files_of(root, spec):
    for rel, data in spec.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def old(path, seconds=86400 * 30):
    t = time.time() - seconds
    os.utime(path, (t, t))


def preview(amiga, src, target, **kw):
    ch = channel(amiga.port)
    return ch, copyplan.plan(ch, copyplan.scan(src), target, src.is_file(), **kw)


def test_states_sizes_and_nothing_written(amiga, tmp_path):
    src = files_of(tmp_path / "src", {"new.txt": b"n" * 10, "same.txt": b"s" * 20,
                                      "changed.txt": b"c" * 30, "sub/newer.txt": b"x" * 40})
    for p in src.rglob("*.txt"):
        old(p)  # PC files from a month ago
    amiga.dirs |= {"Work:dst", "Work:dst/sub"}
    amiga.files.update({"Work:dst/same.txt": b"s" * 20, "Work:dst/changed.txt": b"c" * 31,
                        "Work:dst/sub/newer.txt": b"y" * 40})
    amiga.stamps["Work:dst/changed.txt"] = "2000-01-01 00:00:00"  # older than the PC's
    amiga.stamps["Work:dst/sub/newer.txt"] = time.strftime("%Y-%m-%d %H:%M:%S")
    before = dict(amiga.files)
    writes = amiga.counts.get(23, 0)
    _, made = preview(amiga, src, "Work:dst")
    states = {i.rel: i.state for i in made.items}
    assert states == {"new.txt": "new", "same.txt": "same", "changed.txt": "changed",
                      "sub/newer.txt": "newer"}
    assert amiga.files == before and amiga.counts.get(23, 0) == writes  # changed nothing
    assert amiga.counts.get(35) == 1  # one TREE, not a DIR per folder
    assert made.free == 50000 and made.volume.rstrip(":") == "Work"
    text = copyplan.describe(made, pace.POLITE)
    assert made.token in text and "newer on the Amiga 1" in text and "Overwrites 2 file(s)" in text
    assert "polite" in text


def test_names_that_do_not_fit(amiga, tmp_path):
    src = files_of(tmp_path / "src", {"a" * 31: b"1", "Readme": b"2", "README": b"3", "ok": b"4"})
    if len(list(src.iterdir())) < 4:
        pytest.skip("this file system folds case")
    amiga.dirs.add("Work:dst")
    _, made = preview(amiga, src, "Work:dst")
    by = {i.rel: i for i in made.items}
    assert any("longer than 30" in n for n in by["a" * 31].notes)
    assert "becomes one file" in by["Readme"].problem and "becomes one file" in by["README"].problem
    assert not by["ok"].problem
    assert copyplan.name_problem("snow☃") and copyplan.name_problem("a:b")
    assert not copyplan.name_problem("Grüße")


def test_protected_in_use_room_and_guard(amiga, tmp_path):
    src = files_of(tmp_path / "src", {"locked": b"1" * 10, "busy": b"2" * 10, "big": b"3" * 60000})
    amiga.dirs.add("Work:dst")
    amiga.files.update({"Work:dst/locked": b"x", "Work:dst/busy": b"y" * 3})
    amiga.protect["Work:dst/locked"] = "00000005"
    amiga.busy.add("Work:dst/busy")
    _, made = preview(amiga, src, "Work:dst", guard=lambda fulls: [f for f in fulls if f.endswith("locked")])
    by = {i.rel: i for i in made.items}
    assert any("protected against writing and deleting" in n for n in by["locked"].notes)
    assert any("in use" in n for n in by["busy"].notes)
    assert by["locked"].guarded and not by["busy"].guarded
    assert any(p.startswith("not enough room") for p in made.problems)
    assert "copies 1 of them aside first" in copyplan.describe(made)
    # leaving the big one out makes room
    assert copyplan.blockers(made, {"big"}) == []


def test_plan_carried_out_exactly_and_leave_out(amiga, tmp_path):
    src = files_of(tmp_path / "src", {"a": b"A" * 100, "d/b": b"B" * 100, "d/c": b"C" * 100})
    ch, made = preview(amiga, src, "Work:new/dst")
    copyplan.remember(made)
    assert "Work:new" in made.folders and "Work:new/dst/d" in made.folders
    leave = copyplan.leave_out_set(made, ["d/c"])
    said = copyplan.carry_out(ch, made, leave, copyplan.scan(src))
    assert said.startswith("copied 2 file(s)") and "1 left out" in said
    assert amiga.files["Work:new/dst/a"] == b"A" * 100 and amiga.files["Work:new/dst/d/b"] == b"B" * 100
    assert "Work:new/dst/d/c" not in amiga.files
    with pytest.raises(AmigaError, match="no plan"):
        copyplan.recall(made.token)  # one plan, one copy
    with pytest.raises(AmigaError, match="not in plan"):
        copyplan.leave_out_set(made, ["nope"])


def test_plan_stops_when_something_changed(amiga, tmp_path):
    src = files_of(tmp_path / "src", {"a": b"A" * 100, "b": b"B" * 100})
    amiga.dirs.add("Work:dst")
    amiga.files["Work:dst/b"] = b"old"
    ch, made = preview(amiga, src, "Work:dst")
    amiga.files["Work:dst/b"] = b"someone else wrote this"
    with pytest.raises(copyplan.PlanChanged, match="Work:dst/b changed on the Amiga"):
        copyplan.carry_out(ch, made, set(), copyplan.scan(src))
    assert "Work:dst/a" not in amiga.files  # nothing went
    ch, made = preview(amiga, src, "Work:dst")
    (src / "a").write_bytes(b"different and longer")
    with pytest.raises(copyplan.PlanChanged, match="a changed on this PC"):
        copyplan.carry_out(ch, made, set(), copyplan.scan(src))


def test_problems_block_until_left_out(amiga, tmp_path):
    src = files_of(tmp_path / "src", {"x": b"1", "y": b"2"})
    amiga.dirs |= {"Work:dst", "Work:dst/x"}  # a folder where a file should go
    ch, made = preview(amiga, src, "Work:dst")
    with pytest.raises(AmigaError, match="cannot go as it is"):
        copyplan.carry_out(ch, made, set(), copyplan.scan(src))
    assert copyplan.carry_out(ch, made, {"x"}, copyplan.scan(src)).startswith("copied 1 file(s)")


def test_single_file_and_missing_parent(amiga, tmp_path):
    one = tmp_path / "one.bin"
    one.write_bytes(b"z" * 50)
    amiga.dirs.add("Work:d")
    ch, made = preview(amiga, one, "Work:d/one.bin")
    assert [i.state for i in made.items] == ["new"] and not copyplan.blockers(made, set())
    assert copyplan.carry_out(ch, made, set(), copyplan.scan(one)).startswith("copied 1 file(s)")
    _, made = preview(amiga, one, "Work:nowhere/one.bin")
    assert any("not on the Amiga" in p for p in made.problems)


def test_old_daemon_lists_level_by_level(amiga, tmp_path):
    amiga.protocol = 4
    src = files_of(tmp_path / "src", {"s/a": b"1"})
    amiga.dirs |= {"Work:dst", "Work:dst/s"}
    amiga.files["Work:dst/s/a"] = b"1"
    _, made = preview(amiga, src, "Work:dst")
    assert [i.state for i in made.items] == ["same"] and not amiga.counts.get(35)


def test_time_estimate_follows_limit():
    assert copyplan.seconds_for(102400, 10) == 10
    assert copyplan.seconds_for(102400, 10, pace.Limit("kbs", 5)) == 20
    assert copyplan.seconds_for(102400, 10, pace.POLITE, busy=True) == 40
    assert copyplan.seconds_for(102400, 10, pace.Limit("share", 0.5)) == 20


@pytest.fixture
def tools(amiga, monkeypatch):
    import threading

    from amigent import server
    from amigent.channel import Commands

    ctl = Commands("127.0.0.1", 1, amiga.port, timeout=5)
    monkeypatch.setattr(server._session(), "ctl", ctl)
    monkeypatch.setattr(server, "_exclusive", lambda name=None: threading.Lock())
    monkeypatch.setattr(server, "_installs_open", lambda: False)
    yield server
    ctl.close()


def test_amiga_put_preview_then_plan(tools, amiga, tmp_path):
    src = files_of(tmp_path / "src", {"a": b"A" * 100, "b": b"B" * 100, "c": b"C" * 100})
    amiga.dirs.add("Work:dst")
    text = tools.amiga_put(str(src), "Work:dst", preview=True)
    token = text.split("Plan ", 1)[1].split(":", 1)[0]
    assert "new 3" in text and not any(k.startswith("Work:dst/") for k in amiga.files)
    said = tools.amiga_put(plan=token, leave_out=["c"])
    assert said.startswith("copied 2 file(s) to Work:dst as planned") and "Work:dst/c" not in amiga.files


def test_amiga_put_plan_asks_again_after_a_change(tools, amiga, tmp_path):
    src = files_of(tmp_path / "src", {"a": b"A" * 100})
    amiga.dirs.add("Work:dst")
    text = tools.amiga_put(str(src), "Work:dst", preview=True, speed="10")
    assert "limited to 10 KB/s" in text
    token = text.split("Plan ", 1)[1].split(":", 1)[0]
    amiga.files["Work:dst/a"] = b"meanwhile"
    said = tools.amiga_put(plan=token)
    assert said.startswith("nothing was copied: since the preview, Work:dst/a changed on the Amiga")
    assert "Preview of the copy" in said and token not in said.split("Preview", 1)[1]
    assert amiga.files["Work:dst/a"] == b"meanwhile"
    new = said.split("Plan ", 1)[1].split(":", 1)[0]
    assert tools.amiga_put(plan=new).startswith("copied 1 file(s)")
    assert amiga.files["Work:dst/a"] == b"A" * 100


def test_amiga_put_speed_is_checked(tools, tmp_path):
    src = files_of(tmp_path / "src", {"a": b"A"})
    with pytest.raises(AmigaError, match="speed is full, polite"):
        tools.amiga_put(str(src), "Work:dst", speed="warp 9")


def test_agent_big_copies_are_polite_by_default(tools, tmp_path, monkeypatch):
    monkeypatch.delenv("AMIGENT_SPEED", raising=False)
    small = files_of(tmp_path / "small", {"a": b"x" * 100})
    big = files_of(tmp_path / "big", {"a": b"x" * (pace.SMALL_COPY + 1)})
    assert tools._pacer("", small, "Work:x", "put") is None
    p = tools._pacer("", big, "Work:x", "put")
    assert p.limit == pace.POLITE and p.total == pace.SMALL_COPY + 1  # unknown line: slow
    assert tools._pacer("full", big, "Work:x", "put").limit == pace.FULL
    assert tools._pacer("", tmp_path / "in", "Work:x", "get", total=-1).limit == pace.POLITE


def test_remote_desktop_previews_and_sends_by_plan(amiga, tmp_path):
    import threading
    import zlib

    from amigent.viewer import Viewer

    amiga.dirs.add("Work:in")
    amiga.files["Work:in/same"] = b"S" * 50
    amiga.files["Work:in/old"] = b"O" * 10
    viewer = Viewer("127.0.0.1", screen_port=amiga.port)
    events = []
    viewer.event = lambda kind, **kw: events.append((kind, kw))
    try:
        plan = viewer.preview_upload("Work:in", [
            {"name": "same", "size": 50, "mtime": 0, "crc": zlib.crc32(b"S" * 50)},
            {"name": "old", "size": 12, "mtime": 0},
            {"name": "fresh", "size": 5, "mtime": time.time() * 1000}])
        states = {i["rel"]: i["state"] for i in plan["items"]}
        assert states == {"same": "same", "old": "newer", "fresh": "new"}  # the PC's is from 1970
        assert plan["counts"]["new"] == 1 and plan["bytes"] == 17
        threading.Thread(target=viewer._upload_worker, daemon=True).start()
        job = viewer.queue_upload("Work:in", "fresh", b"F" * 5, False, plan["token"])
        assert job["path"] == "Work:in/fresh"
        amiga.files["Work:in/old"] = b"someone else"
        refused = viewer.queue_upload("Work:in", "old", b"N" * 12, False, plan["token"])
        assert refused["changed"] and "changed on the Amiga" in refused["error"]
        deadline = time.monotonic() + 5
        while amiga.files.get("Work:in/fresh") != b"F" * 5 or not any(
                k == "upload" and kw["state"] == "done" for k, kw in events):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert amiga.files["Work:in/old"] == b"someone else"
    finally:
        viewer.ctl.close()


def test_remote_desktop_controls_a_running_copy(tmp_path):
    from amigent.viewer import Viewer

    viewer = Viewer("127.0.0.1", screen_port=1)
    events = []
    viewer.event = lambda kind, **kw: events.append((kind, kw))
    p = pace.Pacer("127.0.0.1", pace.POLITE, 20.0, label="agent copy", total=1000)
    p.take(100)
    viewer._show_transfers()
    assert events[-1][0] == "transfers" and events[-1][1]["items"][0]["label"] == "agent copy"
    viewer.submit({"t": "transfer", "id": p.id, "paused": True, "limit": "25%"})
    p._look(p.clock.now(), force=True)
    assert p.paused and p.limit == pace.Limit("share", 0.25)
    viewer.submit({"t": "transfer", "id": p.id, "limit": "lots"})
    assert events[-1][0] == "toast"
    viewer.last_input = time.monotonic()
    viewer._note_use(0.0)
    assert pace.board.beat("127.0.0.1", time.time())["active"]
    p.finish()
    viewer._show_transfers()
    assert events[-1] == ("transfers", {"items": []})


def test_every_plan_word_has_a_text_in_every_language():
    import json
    import re
    from pathlib import Path

    src = Path(copyplan.__file__).read_text(encoding="utf-8")
    keys = {f"note_{c}" for c in re.findall(r'\.note\("([a-z_]+)"', src)}
    keys |= {f"problem_{c}" for c in re.findall(r'\.stop\("([a-z_]+)"', src)}
    keys |= {f"state_{s}" for s in ("new", "changed", "same", "newer")} | {"note_guarded"}
    keys |= {"speed_full", "speed_polite", "transfer_pause", "transfer_resume", "transfer_paused"}
    assert {"note_long", "note_in_use", "problem_case"} <= keys
    folder = Path(copyplan.__file__).parent / "web" / "locales"
    for path in folder.glob("*.json"):
        texts = json.loads(path.read_text(encoding="utf-8"))
        assert keys <= texts.keys(), (path.name, keys - texts.keys())
