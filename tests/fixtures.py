"""테스트용 로컬 서버 — 운영계 대신 쓴다. 테스트는 운영계에 요청하지 않는다."""
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

BODIES = {
    "ok": (200, b'{"ok":true}', "application/json"),
    "down": (503, b'{"ok":false}', "application/json"),
    "html": (200, "<html>점검 중</html>".encode(), "text/html; charset=utf-8"),
    "slow": (200, b'{"ok":true}', "application/json"),
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        srv = self.server
        srv.paths.append(self.path)
        if srv.mode == "slow":
            time.sleep(0.5)
        status, body, ctype = BODIES[srv.mode]
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:  # 느린 응답을 기다리지 않고 끊은 요청
            pass

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    srv.mode = "ok"
    srv.paths = []
    srv.base = f"http://127.0.0.1:{srv.server_address[1]}"
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
