"""1.7.0: redirections in a job (#59), clicks and windows (#60, #61), replacing a file (#62),
sampling an ARexx port (#63)."""
import re
import struct
import zlib
from types import SimpleNamespace

import pytest

from amigent import server
from amigent.errors import AmigaError

from test_protocol2 import fake_amigentd, text


@pytest.mark.parametrize("line", [
    "BoingCastBench QUICK >RAM:out", "List C: NOHEAD >>RAM:out", "List C: > RAM:out", "List C: >RAM:out NOHEAD",
    'List "C:a b" >"RAM:o x"', "List C: <NIL: >RAM:out", "Echo >RAM:o hi", "List C:\t>RAM:out",
    'Echo "a *" b" >RAM:out'])
def test_a_redirection_anywhere_on_the_line_is_kept(line):
    assert server._redirect(line, ">PIPE:j") == (line, True)


@pytest.mark.parametrize("line", [
    'Echo "x >RAM:e"', "Echo hi>RAM:i", "List C: ; >RAM:f", "List C: *>RAM:err", "List C: <NIL:",
    'Echo "a *" >b"', 'Echo "two words" x', "Eval 5+3"])
def test_what_only_looks_like_a_redirection(line):
    word, rest = line.split(None, 1)
    assert server._redirect(line, ">PIPE:j") == (f"{word} >PIPE:j {rest}", False)


WINDOWS = ("S\t08000010\t640\t256\tWorkbench Screen\t\t3\t4\n"
           "W\t0000aa10\t10\t20\t300\t100\ta\tEnter code\t0a000040\n"
           "W\t0000bb20\t0\t0\t640\t256\tb\t\t00000000\n")


def test_windows_only_with_owner():
    seen = []
    amiga = fake_amigentd(2, {15: text(WINDOWS)}, seen)
    tree = amiga.windows()
    assert [i["kind"] for i in tree] == ["screen", "window", "window"]
    assert tree[1]["owner"] == 0x0A000040 and tree[2]["owner"] == 0
    assert struct.unpack(">BB", [c for c in seen if c[0] == 15][0][:2]) == (15, 2)


def test_an_older_amigentd_sends_the_gadgets_too():
    old = "S\t10\t640\t256\tWB\nW\taa10\t1\t2\t3\t4\ta\tShell\nG\taa10\t0\t1\t1\t1\t1\tsys\t\tclose\n"
    tree = fake_amigentd(2, {15: text(old)}, []).windows()
    assert [i["kind"] for i in tree] == ["screen", "window"] and tree[1]["owner"] == 0


def win(ident, title, x=10, y=20, w=300, h=100, owner=0):
    return {"kind": "window", "id": ident, "title": title, "x": x, "y": y, "w": w, "h": h,
            "active": False, "owner": owner}


def close_gadget(ident):
    return {"kind": "gadget", "window": ident, "id": "1", "type": "sys", "label": "close", "disabled": False,
            "selected": False, "x": 10, "y": 20, "w": 20, "h": 12}


class Screen:
    def __init__(self, *items):
        self.items, self.clicks, self.closes = list(items), [], True

    def ui_tree(self, handle=0):
        return list(self.items)

    def windows(self, handle=0):
        return [i for i in self.items if i["kind"] != "gadget"]

    def click(self, x, y, button="left", double=False):
        self.clicks.append((x, y))
        if self.closes:
            hit = next(i for i in self.items if i["kind"] == "window" and i["x"] <= x < i["x"] + i["w"]
                       and i["y"] <= y < i["y"] + i["h"])
            self.items = [i for i in self.items if hit["id"] not in (i.get("id"), i.get("window"))]


@pytest.fixture
def screen(monkeypatch, machine_session):
    it = Screen(win("0000aa10", "Enter code"), close_gadget("0000aa10"), win("0000bb20", "", 0, 0, 640, 256))
    monkeypatch.setattr(machine_session, "screen", it)
    monkeypatch.setattr(server, "_with_screen", lambda fn: fn())
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    return it


def test_a_gadget_number_needs_a_window(screen):
    with pytest.raises(AmigaError, match="needs window="):
        server.amiga_ui_click(number=1)
    assert not screen.clicks


def test_click_only_where_the_window_is_in_front(screen):
    server.amiga_click(30, 40, window="enter")
    assert screen.clicks == [(30, 40)]
    with pytest.raises(AmigaError, match="no window matches"):  # closed by that click
        server.amiga_click(30, 40, window="enter")
    screen.items.insert(0, win("0000cc30", "On top"))
    screen.items.append(win("0000dd40", "Below"))
    for place, message in ((( 30, 40), "'On top' is there"), ((700, 40), "no window is there")):
        with pytest.raises(AmigaError, match=message):
            server.amiga_click(*place, window="Below")
    assert len(screen.clicks) == 1


def test_close_a_window_by_id(screen):
    with pytest.raises(AmigaError, match="is now 'Enter code'"):
        server.amiga_window_close("aa10", title="Other")
    with pytest.raises(AmigaError, match="no close gadget"):
        server.amiga_window_close("0000bb20")
    assert "closed window" in server.amiga_window_close("0000AA10", title="enter")
    assert screen.clicks == [(20, 26)]
    with pytest.raises(AmigaError, match="is gone"):
        server.amiga_window_close("0000aa10")


def test_close_says_when_the_program_keeps_the_window(screen):
    screen.closes = False
    assert "still open" in server.amiga_window_close("0000aa10")


def test_close_refuses_a_covered_window(screen):
    screen.items.insert(0, win("0000cc30", "On top"))
    with pytest.raises(AmigaError, match="'On top' is there"):
        server.amiga_window_close("0000aa10")
    assert not screen.clicks


def test_windows_names_the_task(screen, monkeypatch):
    screen.items[0]["owner"] = 0x0A000040
    monkeypatch.setattr(server, "_tasks", lambda: [SimpleNamespace(address=0x0A000040, label="BoingCast")])
    said = server.amiga_windows()
    assert "0000aa10 'Enter code' (10,20 300x100), task BoingCast" in said and "close" not in said


class Disk:
    """Files, and what AmigaDOS does to them; a put or a copy can be made to fail."""

    def __init__(self, **broken):
        self.data, self.broken, self.copies = {"C:prog": b"old program"}, broken, []

    def stat(self, path):
        if path not in self.data:
            raise AmigaError("object not found", 1, 205)
        return {"size": str(len(self.data[path]))}

    def checksum(self, path, size=0):
        return zlib.crc32(self.data[path])

    def exec(self, command, cd=None, timeout=30):
        a, b = re.fullmatch(r'Copy "(.+)" "(.+)" CLONE QUIET', command).groups()
        self.copies.append((a, b))
        if self.broken.get("copy") == len(self.copies):
            return SimpleNamespace(rc=20, output="disk full")
        self.data[b] = self.data[a] if self.broken.get("bad_copy") != len(self.copies) else b"x"
        return SimpleNamespace(rc=0, output="")


@pytest.fixture
def replace(monkeypatch, machine_session, tmp_path):
    local = tmp_path / "prog"
    local.write_bytes(b"new program, longer")

    def run(disk, put=None):
        monkeypatch.setattr(machine_session, "ctl", disk)
        monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
        monkeypatch.setattr(server, "amiga_mkdir", lambda path: "")
        monkeypatch.setattr(server, "_installs_open", lambda: False)
        monkeypatch.setattr(server.files, "put", put or (
            lambda ctl, src, path: ctl.data.__setitem__(path, src.read_bytes())))
        return server.amiga_replace_file(str(local), "C:prog", "Work:Backup")
    return run


def test_replace_keeps_the_old_file_and_checks(replace):
    disk = Disk()
    said = replace(disk)
    assert disk.data == {"C:prog": b"new program, longer", "Work:Backup/prog": b"old program"}
    assert f"{zlib.crc32(b'old program'):08x}" in said and f"{zlib.crc32(b'new program, longer'):08x}" in said
    assert "already that file" in replace(disk)


def test_replace_puts_the_old_file_back(replace):
    def half(ctl, src, path):
        ctl.data[path] = src.read_bytes()[:5]

    def lost(ctl, src, path):
        ctl.data[path] = b""
        raise OSError("connection lost")

    for put in (half, lost):
        disk = Disk()
        with pytest.raises(AmigaError, match="the old file is back$"):
            replace(disk, put)
        assert disk.data["C:prog"] == b"old program"


def test_replace_touches_nothing_without_a_good_backup(replace):
    for broken in ({"copy": 1}, {"bad_copy": 1}):
        disk = Disk(**broken)
        with pytest.raises(AmigaError):
            replace(disk)
        assert disk.data["C:prog"] == b"old program"
    disk = Disk()
    disk.data["Work:Backup/prog"] = b"older"
    with pytest.raises(AmigaError, match="exists already"):
        replace(disk)
    assert disk.data == {"C:prog": b"old program", "Work:Backup/prog": b"older"}
    disk = Disk()
    del disk.data["C:prog"]
    with pytest.raises(AmigaError, match="not there"):
        replace(disk)


def test_replace_says_where_the_old_file_is_when_it_cannot_go_back(replace):
    disk = Disk(copy=2)
    with pytest.raises(AmigaError, match="It is in Work:Backup/prog"):
        replace(disk, lambda ctl, src, path: ctl.data.__setitem__(path, b"?"))


def test_replace_does_not_take_another_error_for_absent(replace):
    disk = Disk()
    disk.stat = lambda path: (_ for _ in ()).throw(AmigaError("not a DOS disk", 1, 225))
    with pytest.raises(AmigaError, match="not a DOS disk"):
        replace(disk)


def test_sample_runs_one_script_on_the_amiga(monkeypatch, machine_session):
    written, started = {}, []
    monkeypatch.setattr(machine_session, "ctl", SimpleNamespace(write_file=written.__setitem__))
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server, "_start_job", lambda c, title="": started.append((c, title)) or 7)
    monkeypatch.setattr(server, "_wait_job", lambda n, wait: "0.01 rc=0 idle")
    monkeypatch.setattr(server, "amiga_cpu", lambda seconds: f"cpu {seconds}")
    assert server.amiga_arexx_sample("BOINGCAST", "TITLE 'x'", 5, 20, cpu=True) == "0.01 rc=0 idle\ncpu 20"
    (name, script), = written.items()
    body = script.decode()
    assert "address 'BOINGCAST' 'TITLE ''x'''" in body and "next > 20" in body
    assert started[0][0] == f"rx {name}\nDelete {name} QUIET"
    for port, command in (("A'B", "X"), ("A", "X\nY"), ("A", " ")):
        with pytest.raises(AmigaError):
            server.amiga_arexx_sample(port, command)


def test_job_of_several_lines_redirects_each_line(monkeypatch):
    """Without the pipe, Execute's own redirection ends before its lines run: each line appends itself."""
    from amigent import server
    sent = []
    monkeypatch.setattr(server, "_next_job", lambda: 9)
    monkeypatch.setattr(server, "_amigentd_path", lambda: "")
    monkeypatch.setattr(server, "_with_ctl", lambda f: f())
    monkeypatch.setattr(server, "perform", lambda ctl, reqs: sent.extend(reqs) or [None] * len(reqs))
    monkeypatch.setattr(server, "_session", lambda: type("S", (), {"ctl": None})())
    server._start_job("rx RAM:a.rexx\nIf WARN\nDelete RAM:a.rexx QUIET\nEndIf")
    body = [r for r in sent if r.path.endswith("lines")][0].payload.decode()
    script = [r for r in sent if r.path.endswith("script")][0].payload.decode()
    assert "Execute" in script and "lines" in script and "done" in script
    assert "rx >>" in body and "Delete >>" in body
    assert "If WARN" in body and "EndIf" in body and "If >>" not in body and "EndIf >>" not in body


def test_no_tab_goes_through_t_str():
    """t_str turns tabs into spaces (it carries names and free text): a field's
    tab must come from t_tab, or the PC sees "P AK0" where it splits "P\\tAK0"."""
    import re
    from pathlib import Path
    code = (Path(__file__).resolve().parent.parent / "src/native/amiga/daemon/amigentd.c").read_text(encoding="latin-1")
    assert not re.search(r't_str\([^;]*\\t', code)


def test_a_device_error_says_what_it_means():
    from amigent import channel
    from amigent.errors import AmigaError
    e = channel._device_words(AmigaError("device error 29 near byte $0", 1))
    assert str(e) == "device error 29 (no disk in the drive) near byte $0" and e.code == 1
    same = AmigaError("device error 99 near byte $0", 1)
    assert channel._device_words(same) is same
