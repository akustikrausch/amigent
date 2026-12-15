"""A refused POST must reach the page as an answer, not as a reset connection."""

import re
import socket
import threading
from pathlib import Path

import pytest

from amigent import fleet, webserver

WEB = Path(webserver.__file__).with_name("web")


@pytest.fixture
def server():
    class Gate:
        token = "tok"
        port = 0

    handler = type("H", (webserver._Handler,), {"viewer": Gate})
    httpd = webserver.QuietServer(("127.0.0.1", 0), handler)
    Gate.port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Gate.port
    httpd.shutdown()
    httpd.server_close()


def _post(port: int, path: str, length: int, send: int, extra: str = "") -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                  f"Content-Length: {length}\r\n{extra}\r\n".encode())
        s.sendall(b"x" * send)  # a client that sends everything before it reads, as fetch does
        got = b""
        while chunk := s.recv(65536):
            got += chunk
        return got


@pytest.mark.parametrize("path,length", [
    ("/api/upload?t=wrong", 4 << 20),
    ("/api/upload?t=tok", webserver.MAX_UPLOAD + 1),
    ("/api/turns?t=tok", webserver.MAX_MESSAGE + 1),
])
def test_refusal_arrives_after_the_body(server, path, length):
    answer = _post(server, path, length, min(length, 4 << 20))
    status = answer.split(b"\r\n", 1)[0]
    assert status.split()[1] in (b"403", b"413")
    assert b"Connection: close" in answer


def test_too_large_names_the_limit(server):
    answer = _post(server, "/api/upload?t=tok", webserver.MAX_UPLOAD + 1, 1 << 20)
    assert b"at most 512 MB" in answer


def test_missing_length_is_refused_without_waiting(server):
    answer = _post(server, "/api/upload?t=tok", 0, 0, "Transfer-Encoding: chunked\r\n")
    assert answer.startswith(b"HTTP/1.1 400")


def test_pages_know_the_server_limits():
    viewer = (WEB / "viewer.js").read_text()
    fleet_js = (WEB / "fleet.js").read_text()
    assert int(re.search(r"MAX_UPLOAD = (\d+) \* 2 \*\* 20", viewer)[1]) << 20 == webserver.MAX_UPLOAD
    assert int(re.search(r"BATCH_FILE_MAX = (\d+) \* 2 \*\* 20", fleet_js)[1]) << 20 == fleet.BATCH_FILE_MAX
