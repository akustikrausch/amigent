"""The upload worker must survive a broken line, including during negotiation."""

import queue

import pytest

from amigent import files, transfer
from amigent.channel import AmigaChannel
from amigent.viewer import Viewer
from fakeamiga import FakeAmiga


@pytest.mark.parametrize("when", ["probe", "block"])
def test_upload_worker_accepts_retry_after_disconnect(monkeypatch, when):
    fake = FakeAmiga()
    fake.protocol = 6
    fake.info.update(publish="1", readrange="1", appendat="1")
    fake.add("RAM:out", b"original")
    viewer = Viewer("127.0.0.1", screen_port=fake.port)
    data = b"x" * (files.STAGE_FROM + 1)
    events, offsets = [], []
    feature, append = AmigaChannel.file_feature, AmigaChannel.append_at

    def probe(ch, name):
        if when == "probe" and not events:
            raise ConnectionResetError("lost on probe")
        return feature(ch, name)

    def send(ch, path, offset, block):
        if when == "block" and offset and not events:
            raise ConnectionResetError("lost on block")
        offsets.append(offset)
        return append(ch, path, offset, block)

    def event(kind, **fields):
        if kind == "upload" and fields["state"] in ("failed", "done"):
            events.append((fields["state"], fake.files["RAM:out"]))

    monkeypatch.setattr(AmigaChannel, "file_feature", probe)
    monkeypatch.setattr(AmigaChannel, "append_at", send)
    monkeypatch.setattr(viewer, "event", event)
    try:
        for _ in range(2):
            viewer.queue_upload("RAM:", "out", data, overwrite=True)
        original_get = viewer.uploads.get
        monkeypatch.setattr(viewer.uploads, "get", lambda: original_get(block=False))
        with pytest.raises(queue.Empty):
            viewer._upload_worker()
        assert events == [("failed", b"original"), ("done", data)]
        assert offsets == list(range(0, len(data), transfer.STAGE_BLOCK))
    finally:
        viewer.ctl.close()
        fake.close()
