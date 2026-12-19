"""Check the PNG delivered by the installed MCP tool, including changed regions."""

import asyncio
import base64
import io

import pytest
from PIL import Image

from amigent import roster, server


@pytest.mark.parametrize("changed", [False, True])
def test_screenshot_preserves_more_than_256_colours(monkeypatch, changed):
    source = Image.new("RGB", (256, 64))
    source.putdata([(x, y, 77) for y in range(64) for x in range(256)])

    class Screen:
        width, height = source.size

        def capture(self, *region):
            return source

        def pause_left(self, ask=True):
            return 0

        def close(self):
            pass

    entry = roster.remember("RTG test", "192.0.2.120")
    session, _ = server.sessions.resolve(entry["id"])
    monkeypatch.setattr(session, "screen", Screen())
    try:
        result = asyncio.run(server.mcp.call_tool(
            "amiga_screenshot", {"machine": entry["id"], "changed": changed}))
    finally:
        session.lookout._pool.shutdown(wait=True)
    [picture] = [item for item in result if item.type == "image"]
    assert picture.mimeType == "image/png"
    with Image.open(io.BytesIO(base64.b64decode(picture.data))) as decoded:
        assert decoded.convert("RGB").tobytes() == source.tobytes()
