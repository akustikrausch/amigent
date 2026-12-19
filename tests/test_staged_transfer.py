"""Failure and replay at the points where a transfer changes the filesystem."""

import io
import zlib

import pytest

from amigent import files, transfer
from amigent.channel import AmigaChannel
from amigent.errors import AmigaError
from fakeamiga import FakeAmiga


@pytest.fixture
def connection():
    fake = FakeAmiga()
    fake.protocol = 6
    fake.info.update(publish="1", readrange="1", appendat="1")
    ch = AmigaChannel("127.0.0.1", fake.port, timeout=5, key="")
    try:
        yield ch, fake
    finally:
        ch.close()
        fake.close()


@pytest.mark.parametrize("lost", ["append", "publish"])
def test_lost_reply(connection, tmp_path, monkeypatch, lost):
    ch, fake = connection
    data = bytes(range(251)) * 600
    original = b"original destination"
    fake.add("RAM:out", original)
    local = tmp_path / "input"
    local.write_bytes(data)
    received = []
    write = ch.append_at
    publish = ch.publish

    def write_then_drop(path, offset, block):
        assert fake.files["RAM:out"] == original
        write(path, offset, block)
        if lost == "append" and offset and not received:
            received.append("append")
            raise ConnectionResetError("lost append reply")

    def publish_then_drop(stage, target):
        publish(stage, target)
        if lost == "publish" and not received:
            received.append("publish")
            raise ConnectionResetError("lost publish reply")

    monkeypatch.setattr(ch, "append_at", write_then_drop)
    monkeypatch.setattr(ch, "publish", publish_then_drop)
    assert files.put(ch, local, "RAM:out").startswith("copied 1 file")
    assert received == [lost]
    assert fake.files == {"RAM:out": data}
    assert all("ag-" not in path for path in fake.dirs)
    output = tmp_path / "saved"
    assert files.get(ch, "RAM:out", output).startswith("saved ")
    assert output.read_bytes() == data


def test_changed_source_preserves_destination(connection):
    ch, fake = connection
    fake.add("RAM:out", b"original")
    with pytest.raises(AmigaError, match="differs"):
        transfer.send(ch, io.BytesIO(b"new"), "RAM:out", 3, zlib.crc32(b"old"))
    assert fake.files == {"RAM:out": b"original"}


def test_failed_commit_keeps_both_files(connection, monkeypatch):
    ch, fake = connection
    fake.add("RAM:out", b"original")

    def refuse(stage, target):
        raise AmigaError("disk full", 1)

    monkeypatch.setattr(ch, "publish", refuse)
    with pytest.raises(AmigaError, match="disk full.*Inspect RAM:ag-"):
        transfer.send(ch, io.BytesIO(b"new"), "RAM:out", 3, zlib.crc32(b"new"))
    assert fake.files["RAM:out"] == b"original"
    assert b"new" in fake.files.values()


def test_bad_download_keeps_local_file(connection, tmp_path, monkeypatch):
    ch, fake = connection
    fake.add("RAM:in", b"source")
    output = tmp_path / "out"
    output.write_bytes(b"original")
    monkeypatch.setattr(ch, "checksum", lambda path, size: 0)
    with pytest.raises(AmigaError, match="differs"):
        files.get(ch, "RAM:in", output)
    assert output.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [output]


def test_range_limits(connection):
    ch, fake = connection
    fake.add("RAM:in", b"abc")
    assert ch.read_range("RAM:in", 1, 1) == b"b"
    assert ch.read_range("RAM:in", 2**31, 100) == b""
    assert ch.read_range("RAM:in", 2**32 - 1, 1) == b""
    with pytest.raises(ValueError):
        ch.read_range("RAM:in", 2**32, 1)
    with pytest.raises(ValueError):
        ch.read_range("RAM:in", 0, 65536)


def test_inline_binary_and_checked_append(connection, monkeypatch):
    import base64
    from amigent import server

    ch, fake = connection
    monkeypatch.setattr(server._session(), "ctl", ch)
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    data = b"\x00\xffhello"
    encoded = base64.b64encode(data).decode()
    for _ in range(2):
        server.amiga_write_text("RAM:out", encoded, encoding="base64", expected_offset=0)
    assert fake.files["RAM:out"] == data
    assert server.amiga_read_text("RAM:out", encoding="base64", length=2) == "AP8="
    with pytest.raises(AmigaError):
        server.amiga_write_text("RAM:out", "changed", expected_offset=0)
    with pytest.raises(ValueError):
        server.amiga_write_text("RAM:out", "bad!", encoding="base64")


def test_restart_reuses_checked_prefix(connection, monkeypatch):
    ch, fake = connection
    data = b"a" * transfer.BLOCK + b"last"
    crc = zlib.crc32(data)
    write = ch.append_at
    offsets = []

    def disconnect(stage, offset, block):
        if offset:
            raise ConnectionResetError("network down")
        write(stage, offset, block)

    monkeypatch.setattr(ch, "append_at", disconnect)
    with pytest.raises(ConnectionResetError):
        transfer.send(ch, io.BytesIO(data), "RAM:out", len(data), crc)
    assert "RAM:out" not in fake.files
    ch.close()
    fresh = AmigaChannel(ch.host, ch.port, key="")
    append = fresh.append_at

    def record(stage, offset, block):
        offsets.append(offset)
        append(stage, offset, block)

    monkeypatch.setattr(fresh, "append_at", record)
    try:
        transfer.send(fresh, io.BytesIO(data), "RAM:out", len(data), crc)
    finally:
        fresh.close()
    assert offsets == [transfer.BLOCK]
    assert fake.files == {"RAM:out": data} and not fake.dirs
    assert not fake.counts.get(22)  # no successful block crossed the wire twice


@pytest.mark.parametrize("packed", [False, True])
def test_append_packing_preserves_offset(connection, monkeypatch, packed):
    ch, fake = connection
    fake.info["appendpack"] = str(int(packed))
    ch.connect()
    monkeypatch.setattr(ch.policy, "upload", lambda: True)
    wire = []
    send = ch._send

    def capture(data):
        if data[0] == 51:
            wire.append(len(data))
        send(data)

    monkeypatch.setattr(ch, "_send", capture)
    data = b"compressible" * 500
    fake.add("RAM:file", b"x")
    ch.append_at("RAM:file", 1, data)
    assert (wire[0] < len(data)) == packed
    assert fake.files["RAM:file"] == b"x" + data


def test_retained_backup_reports_success(connection, monkeypatch):
    ch, fake = connection
    fake.add("RAM:out", b"previous")
    publish = ch.publish

    def busy_backup(stage, target):
        fake.add(stage + ".old", fake.files[target])
        publish(stage, target)

    monkeypatch.setattr(ch, "publish", busy_backup)
    warning = transfer.send(ch, io.BytesIO(b"new"), "RAM:out", 3, zlib.crc32(b"new"))
    assert "Published successfully" in warning and "RAM:ag-" in warning
    assert fake.files["RAM:out"] == b"new"
    assert b"previous" in fake.files.values()


def test_cli_resumes_on_older_daemon(connection, monkeypatch, tmp_path):
    ch, fake = connection
    fake.info.pop("publish")
    data = b"existing prefix" + b"a" * (transfer.BLOCK + 10)
    fake.add("RAM:out", data[:15])
    local = tmp_path / "input"
    local.write_bytes(data)
    facade = transfer.Commands(ch.host, screen_port=ch.port)
    monkeypatch.setattr(transfer, "Commands", lambda *a, **kw: facade)
    transfer.upload(ch.host, local, "RAM:out")
    assert fake.files == {"RAM:out": data}
    assert fake.counts[23] == 2


@pytest.mark.parametrize("staged", [True, False])
def test_viewer_releases_connection_between_chunks(connection, monkeypatch, staged):
    import threading
    from amigent.viewer import Viewer

    ch, fake = connection
    if not staged:
        fake.info.pop("publish")
    ctl = transfer.Commands(ch.host, screen_port=ch.port)
    viewer = Viewer.__new__(Viewer)
    viewer.ctl, viewer.ctl_lock, viewer.enabled = ctl, threading.Lock(), True
    data = b"x" * (2 * transfer.BLOCK + 1)
    job = {"id": "test", "path": "RAM:out", "size": len(data)}
    progress = []

    def event(kind, state, **fields):
        if state == "sending":
            assert not viewer.ctl_lock.locked()
            progress.append(fields["done"])

    viewer.event = event
    try:
        viewer._upload(job, data)
    finally:
        ctl.close()
    assert len(progress) >= 3 and progress[-1] == len(data)
    assert fake.files == {"RAM:out": data}


def test_small_downloads_pipeline_data_and_crc(connection, tmp_path, monkeypatch):
    ch, fake = connection
    fake.dirs.add("RAM:tree")
    for name in ("a", "b", "c"):
        fake.add("RAM:tree/" + name, name.encode())
    batches = []
    pipeline = ch.pipeline

    def capture(requests):
        batches.append([r.cmd for r in requests])
        return pipeline(requests)

    monkeypatch.setattr(ch, "pipeline", capture)
    files.get(ch, "RAM:tree", tmp_path / "out")
    assert [22, 22, 22, 29, 29, 29] in batches
    assert (tmp_path / "out/c").read_bytes() == b"c"


def test_resume_replaces_an_unrelated_prefix(connection, monkeypatch):
    ch, fake = connection
    original = b"before"
    fake.add("RAM:out", original)
    old = b"x" * (transfer.BLOCK + 1)
    append = ch.append_at

    def drop(stage, offset, data):
        if offset:
            raise ConnectionResetError("offline")
        append(stage, offset, data)

    with monkeypatch.context() as patch:
        patch.setattr(ch, "append_at", drop)
        with pytest.raises(ConnectionResetError):
            transfer.send(ch, io.BytesIO(old), "RAM:out", len(old), zlib.crc32(old))
    assert fake.files["RAM:out"] == original
    new = b"y" * len(old)
    transfer.send(ch, io.BytesIO(new), "RAM:out", len(new), zlib.crc32(new))
    assert fake.files == {"RAM:out": new}


@pytest.mark.parametrize("missing", [False, True])
def test_next_upload_after_retained_backup(connection, monkeypatch, missing):
    ch, fake = connection
    fake.add("RAM:out", b"old")
    publish = ch.publish

    def retain(stage, target):
        fake.add(stage + ".old", fake.files[target])
        publish(stage, target)

    with monkeypatch.context() as patch:
        patch.setattr(ch, "publish", retain)
        assert transfer.send(ch, io.BytesIO(b"one"), "RAM:out", 3, zlib.crc32(b"one"))
    if missing:
        ch.delete("RAM:out")
        with pytest.raises(AmigaError):
            transfer.send(ch, io.BytesIO(b"two"), "RAM:out", 3, zlib.crc32(b"two"))
        assert list(fake.files.values()) == [b"old"]
    else:
        transfer.send(ch, io.BytesIO(b"two"), "RAM:out", 3, zlib.crc32(b"two"))
        assert fake.files == {"RAM:out": b"two"} and not fake.dirs


@pytest.mark.parametrize("direction", ["put", "get"])
def test_dead_link_stops_the_tree(connection, tmp_path, monkeypatch, direction):
    ch, fake = connection
    fake.dirs.add("RAM:tree")
    data = b"x" * (transfer.BLOCK + 1)
    for name in ("a", "b", "c"):
        if direction == "put":
            (tmp_path / name).write_bytes(data)
        else:
            fake.add("RAM:tree/" + name, data)
    attempts = []

    def offline(*args):
        attempts.append(args)
        raise AmigaError("link down")

    monkeypatch.setattr(transfer, "send" if direction == "put" else "receive", offline)
    with pytest.raises(AmigaError, match="link down"):
        if direction == "put":
            files.put(ch, tmp_path, "RAM:tree")
        else:
            files.get(ch, "RAM:tree", tmp_path)
    assert len(attempts) == 1


def test_small_uploads_keep_the_write_pipeline(connection, tmp_path, monkeypatch):
    ch, fake = connection
    for i in range(100):
        (tmp_path / str(i)).write_bytes(b"small")
    batches = []
    pipeline = ch.pipeline

    def capture(requests):
        batches.append(sum(r.cmd == 23 for r in requests))
        return pipeline(requests)

    monkeypatch.setattr(ch, "pipeline", capture)
    files.put(ch, tmp_path, "RAM:tree")
    assert max(batches) == 100 and not fake.counts.get(51)


def test_growing_download_checks_the_original_prefix(connection, tmp_path, monkeypatch):
    ch, fake = connection
    fake.add("RAM:log", b"start")
    read = ch.read_range

    def growing(path, offset, length):
        data = read(path, offset, length)
        fake.files[path] += b"more"
        return data

    monkeypatch.setattr(ch, "read_range", growing)
    files.get(ch, "RAM:log", tmp_path / "log")
    assert (tmp_path / "log").read_bytes() == b"start"


def test_new_download_uses_normal_permissions(connection, tmp_path):
    ch, fake = connection
    fake.add("RAM:file", b"new")
    control = tmp_path / "normal"
    control.write_bytes(b"normal")
    target = tmp_path / "file"
    files.get(ch, "RAM:file", target)
    assert target.stat().st_mode == control.stat().st_mode


def test_download_follows_a_symlink(connection, tmp_path):
    ch, fake = connection
    fake.add("RAM:file", b"new")
    target = tmp_path / "referent"
    target.write_bytes(b"old")
    target.chmod(0o640)
    before = target.stat().st_mode
    link = tmp_path / "link"
    try:
        link.symlink_to(target.name)
    except OSError:
        pytest.skip("symlinks unavailable")
    files.get(ch, "RAM:file", link)
    assert link.is_symlink() and target.read_bytes() == b"new"
    assert target.stat().st_mode == before
