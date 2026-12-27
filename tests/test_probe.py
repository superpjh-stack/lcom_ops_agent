from datetime import datetime, timezone

import pytest

from lcompro import probe
from tests.fixtures import closed_port, server  # noqa: F401


def test_base_of_drops_path_and_query():
    assert probe.base_of("https://h.example:8441/guide/usecases?x=1") == "https://h.example:8441"
    assert probe.base_of("https://h.example/login") == "https://h.example"


@pytest.mark.parametrize("bad", ["", "h.example:8441", "ftp://h.example", "https://"])
def test_base_of_rejects_non_http(bad):
    with pytest.raises(ValueError):
        probe.base_of(bad)


def test_health_ok(server):
    server.mode = "ok"
    up, status, ms, error = probe.probe_health(server.base)
    assert (up, status, error) == (True, 200, "") and ms >= 0


def test_health_503_is_down_with_status(server):
    server.mode = "down"
    up, status, ms, error = probe.probe_health(server.base)
    assert (up, status, error) == (False, 503, "status")


def test_health_200_html_is_not_up(server):
    server.mode = "html"
    up, status, ms, error = probe.probe_health(server.base)
    assert (up, status, error) == (False, 200, "body")


def test_health_timeout_does_not_raise(server):
    server.mode = "slow"
    up, status, ms, error = probe.probe_health(server.base, timeout=0.1)
    assert (up, status, error) == (False, 0, "timeout")


def test_health_closed_port_does_not_raise(closed_port):
    up, status, ms, error = probe.probe_health(f"http://127.0.0.1:{closed_port}")
    assert (up, status, error) == (False, 0, "connect")


def test_cert_days_left():
    now = datetime(2026, 12, 27, 6, 0, tzinfo=timezone.utc)
    assert probe.cert_days_left("Mar  8 05:38:48 2027 GMT", now) == 70
    assert probe.cert_days_left("Dec 26 05:38:48 2026 GMT", now) == -2


def test_observe_plain_http_has_no_cert(server):
    server.mode = "ok"
    obs = probe.observe(server.base, now=datetime(2026, 12, 27, 6, 2, 55, tzinfo=timezone.utc))
    assert obs == {"at": "2026-12-27T06:02:55+00:00", "up": True, "status": 200, "ms": obs["ms"],
                   "error": "", "cert_days": None, "cert_error": ""}
    assert server.paths == ["/health"]
