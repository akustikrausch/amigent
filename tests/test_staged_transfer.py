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
    data = bytes(range(251)) * 1200  # past files.STAGE_FROM: the staged way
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


@pytest.mark.parametrize("size", [6, 70000])  # one block and the checked way
def test_bad_download_keeps_local_file(connection, tmp_path, monkeypatch, size):
    ch, fake = connection
    fake.add("RAM:in", (b"source" * 12000)[:size])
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
    data = b"a" * transfer.STAGE_BLOCK + b"last"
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
    assert offsets == [transfer.STAGE_BLOCK]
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
    data = b"existing prefix" + b"a" * (transfer.STAGE_BLOCK + 10)
    fake.add("RAM:out", data[:15])
    local = tmp_path / "input"
    local.write_bytes(data)
    facade = transfer.Commands(ch.host, screen_port=ch.port)
    monkeypatch.setattr(transfer, "Commands", lambda *a, **kw: facade)
    transfer.upload(ch.host, local, "RAM:out")
    assert fake.files == {"RAM:out": data}
    assert fake.counts[23] == 1  # the rest after the 15 bytes there, in one block


@pytest.mark.parametrize("staged", [True, False])
def test_viewer_releases_connection_between_chunks(connection, monkeypatch, staged):
    import threading
    from amigent.viewer import Viewer

    from amigent.viewer import UPLOAD_CHUNK

    ch, fake = connection
    if not staged:
        fake.info.pop("publish")
    ctl = transfer.Commands(ch.host, screen_port=ch.port)
    viewer = Viewer.__new__(Viewer)
    viewer.ctl, viewer.ctl_lock, viewer.enabled = ctl, threading.Lock(), True
    data = b"x" * (files.STAGE_FROM + 1)
    job = {"id": "test", "path": "RAM:out", "size": len(data)}
    progress = []

    def event(kind, state, **fields):
        if state == "sending":
            assert not viewer.ctl_lock.locked()
            progress.append(fields["done"])
        assert state != "failed", fields

    viewer.event = event
    try:
        viewer._upload(job, data)
    finally:
        ctl.close()
    step = transfer.STAGE_BLOCK if staged else UPLOAD_CHUNK
    assert progress == [*range(step, len(data), step), len(data)]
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

