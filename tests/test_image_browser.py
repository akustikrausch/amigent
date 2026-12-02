"""The remote desktop's file browser over a backup image (#67): the page's API and its plumbing."""

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib

import pytest

from amigent import imagebrowser, webserver
from amigent.errors import AmigaError
from diskimages import PfsVolume, Volume, rdb_disk

DAY = (17500, 600, 0)


@pytest.fixture
def backup(private_config):
    folder = private_config / "disks" / "A1200"
    folder.mkdir(parents=True)
    v = PfsVolume(sectors=8192, label="System")
    s = v.mkdir(5, "S", DAY)
    v.add(s, "User-Startup", b"Assign Foo: SYS:Foo\n", DAY, comment="mine")
    v.add(5, "Readme", b"hello", DAY)
    w = Volume(1, 1760, 512, "Work")
    w.add(w.root, "x", b"y")
    path = folder / "backup.hdf"
    path.write_bytes(rdb_disk([("DH0", 0x50465303, v.bytes()), ("DH1", 0x444F5301, w.bytes())]))
    (folder / "backup.hdf.json").write_text(json.dumps({"format": "amigent-disk-image/1",
                                                       "machine": {"name": "A1200"}, "created": "2026-12-01"}))
    return path


def test_found_and_browsed(backup):
    found = imagebrowser.found()
    assert [f["name"] for f in found] == ["backup.hdf"] and found[0]["machine"] == "A1200"
    top = imagebrowser.browse(str(backup))
    assert [p["name"] for p in top["partitions"]] == ["DH0", "DH1"] and top["entries"] == []
    root = imagebrowser.browse(str(backup), "DH0")
    assert root["label"] == "System" and [e["name"] for e in root["entries"]] == ["Readme", "S"]
    s = imagebrowser.browse(str(backup), "DH0", "S")
    assert s["entries"][0] == {"name": "User-Startup", "path": "S/User-Startup", "kind": "file", "size": 20,
                               "date": "2025-11-30 10:00:00", "protection": "----rwed", "comment": "mine",
                               "target": ""}
    hits = imagebrowser.browse(str(backup), "DH0", "", "user-#?")
    assert [e["path"] for e in hits["entries"]] == ["S/User-Startup"]
    assert imagebrowser.take(str(backup), "DH0", "S/User-Startup") == ("User-Startup", b"Assign Foo: SYS:Foo\n")
    with pytest.raises(ValueError):
        imagebrowser.browse(str(backup), "DH9")


class Amiga:
    def __init__(self, files):
        self.files = dict(files)
        self.copies = []

    def stat(self, path):
        if path not in self.files:
            raise AmigaError("object not found", 1, dos_code=205)
        return {"size": len(self.files[path])}

    def checksum(self, path, size=None):
        return zlib.crc32(self.files[path])

    def exec(self, command, cd=None, timeout=30):
        import re
        from types import SimpleNamespace
        a, b = re.fullmatch(r'Copy "(.+)" "(.+)" CLONE QUIET', command).groups()
        self.files[b] = self.files[a]
        return SimpleNamespace(rc=0, output="")


def test_bring_back_replaces_with_a_backup_or_puts_a_missing_file(backup, monkeypatch):
    amiga = Amiga({"System:S/User-Startup": b"broken"})
    monkeypatch.setattr(imagebrowser.files, "put",
                        lambda ctl, src, path: ctl.files.__setitem__(path, src.read_bytes()))
    monkeypatch.setattr(imagebrowser.files, "makedirs", lambda ctl, path: None)
    said = imagebrowser.bring_back(amiga, str(backup), "DH0", "S/User-Startup", "", "System:Old")
    assert amiga.files["System:S/User-Startup"] == b"Assign Foo: SYS:Foo\n"
    assert amiga.files["System:Old/User-Startup"] == b"broken" and "replaced" in said
    said = imagebrowser.bring_back(amiga, str(backup), "DH0", "Readme", "Work:Readme", "")
    assert amiga.files["Work:Readme"] == b"hello" and "was not there" in said


def test_page_api(backup, monkeypatch):
    calls = []

    class FakeViewer:
        token, port = "tok", 0

        def image_list(self):
            return imagebrowser.found()

        def image_browse(self, *a):
            return imagebrowser.browse(*a)

        def image_take(self, *a):
            return imagebrowser.take(*a)

        def image_restore(self, *a):
            calls.append(a)
            if a[2] == "boom":
                raise AmigaError("no line")
            return "replaced"

    viewer = FakeViewer()
    handler = type("H", (webserver._Handler,), {"viewer": viewer})
    server = webserver.QuietServer(("127.0.0.1", 0), handler)
    viewer.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{viewer.port}"
    try:
        def get(route, **q):
            q.setdefault("t", "tok")
            url = f"{base}{route}?" + urllib.parse.urlencode(q)
            with urllib.request.urlopen(url) as r:
                return r.read()

        assert json.loads(get("/api/images"))["images"][0]["name"] == "backup.hdf"
        listing = json.loads(get("/api/image", image=str(backup), partition="DH0", folder="S"))
        assert listing["entries"][0]["name"] == "User-Startup"
        assert get("/api/image/file", image=str(backup), partition="DH0", path="Readme") == b"hello"
        with pytest.raises(urllib.error.HTTPError) as e:
            get("/api/images", t="wrong")
        assert e.value.code == 403

        def post(body):
            req = urllib.request.Request(f"{base}/api/image/restore?t=tok", json.dumps(body).encode(),
                                         method="POST")
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read())

        assert post({"image": str(backup), "partition": "DH0", "path": "Readme",
                     "amiga_path": "Work:Readme"}) == {"said": "replaced"}
        assert calls[0] == (str(backup), "DH0", "Readme", "Work:Readme", "")
        with pytest.raises(urllib.error.HTTPError) as e:
            post({"path": "boom"})
        assert e.value.code == 502
    finally:
        server.shutdown()
