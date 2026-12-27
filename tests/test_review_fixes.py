"""최종 검토에서 나온 문제들 — 각각 재현 테스트."""
import re
import socket
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lcompro import probe, rules, settings, summary, watch
from lcompro.store import Store
from lcompro.web import create_app
from tests.fixtures import server  # noqa: F401
from tests.test_auth import PASSWORD, make_cfg

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)


def obs(minute, **kw):
    base = {"at": (T0 + timedelta(minutes=minute)).isoformat(timespec="seconds"), "up": True, "status": 200,
            "ms": 250, "error": "", "cert_days": 70, "cert_error": ""}
    return {**base, **kw}


# ── 1. 사고는 「해소됐다」 는 증거가 있을 때만 닫는다 ──
def test_open_outage_is_not_closed_by_a_failed_check_after_a_gap(server, tmp_path):
    s = Store(tmp_path / "l.db")
    server.mode = "down"
    watch.run_check(server.base, s, now=T0)
    assert list(s.open_incidents()) == ["health-down"]
    server.mode = "html"                                   # 사흘 뒤 감시가 돌아왔는데 여전히 실패(점검 페이지) — 연속으로 잇지 못한다
    _, events = watch.run_check(server.base, s, now=T0 + timedelta(days=3))
    assert events == [] and list(s.open_incidents()) == ["health-down"]
    server.mode = "ok"
    _, events = watch.run_check(server.base, s, now=T0 + timedelta(days=3, minutes=5))
    assert [(e["type"], e["key"]) for e in events] == [("closed", "health-down")]


def test_cert_incident_survives_an_unreadable_certificate():
    history = [obs(0, cert_days=6)]
    open1, _ = rules.sync({}, rules.evaluate(history), "t1", hold=rules.holds(history[-1]))
    history.append(obs(5, up=False, status=0, error="tls", cert_days=None, cert_error="tls"))   # 만료 순간
    open2, events = rules.sync(open1, rules.evaluate(history), "t2", hold=rules.holds(history[-1]))
    assert "cert-expiry" in open2 and open2["cert-expiry"]["level"] == "위험"
    assert [e["type"] for e in events] == []
    history.append(obs(10, cert_days=89))                  # 새 인증서를 읽었다 — 이제 닫는다
    open3, events = rules.sync(open2, rules.evaluate(history), "t3", hold=rules.holds(history[-1]))
    assert "cert-expiry" not in open3 and ("closed", "cert-expiry") in [(e["type"], e["key"]) for e in events]


def test_slow_incident_is_held_until_a_fast_check():
    assert "health-slow" in rules.holds(obs(0, ms=4000))
    assert "health-slow" in rules.holds(obs(0, up=False, status=0, error="timeout"))
    assert rules.holds(obs(0)) == set()


# ── 2. 로그인 잠금을 속일 수 없게 — 평문 포트는 밖에 열지 않는다 ──
def test_container_does_not_trust_forwarded_headers_from_anyone():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '"*"' not in dockerfile.split("CMD", 1)[1]


def test_compose_publishes_the_port_on_loopback_only():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    ports = re.findall(r'^\s*-\s*"([^"]*:8060)"', compose, flags=re.M)
    assert ports and all(p.startswith("127.0.0.1:") for p in ports)


# ── 3. HTTP 가 아닌 응답에도 예외를 올리지 않는다 ──
def test_health_non_http_answer_does_not_raise():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def answer():
        conn, _ = listener.accept()
        conn.recv(1024)
        conn.sendall(b"HELLO THIS IS NOT HTTP\r\n\r\n")
        conn.close()

    threading.Thread(target=answer, daemon=True).start()
    up, status, ms, error = probe.probe_health(f"http://127.0.0.1:{listener.getsockname()[1]}", timeout=2)
    listener.close()
    assert (up, status, error) == (False, 0, "protocol")


# ── 4. 틀린 포트는 시작할 때 걸린다 ──
@pytest.mark.parametrize("bad", ["https://h.example:99999/login", "https://h.example:84x1/login"])
def test_bad_port_is_rejected_at_load(bad):
    with pytest.raises(ValueError):
        probe.base_of(bad)
    with pytest.raises(settings.SettingsError) as e:
        settings.load({"LCOMPRO_TARGET_URL": bad, "LCOMPRO_ADMIN_PASSWORD": "p" * 12, "LCOMPRO_SESSION_SECRET": "s" * 32})
    assert "LCOMPRO_TARGET_URL" in str(e.value)


# ── 5. 오늘의 「기대」 는 시작된 5분 칸 수다 ──
def test_expected_counts_the_slot_that_has_started():
    day = datetime(2026, 12, 27, tzinfo=summary.KST).date()
    at_1407 = summary.daily(day, [], [], {}, now=datetime(2026, 12, 27, 14, 7, tzinfo=summary.KST))
    assert at_1407["expected"] == 170                      # 00:00 … 14:05 칸
    at_0100 = summary.daily(day, [], [], {}, now=datetime(2026, 12, 27, 1, 0, tzinfo=summary.KST))
    assert at_0100["expected"] == 12                       # 01:00 칸은 아직 시작 전


# ── 6. 가동률 옆에 몇 번 점검한 값인지 보인다 ──
def test_uptime_shows_how_many_checks_it_rests_on(tmp_path):
    app = create_app(make_cfg(tmp_path))
    app.state.clock = lambda: datetime(2026, 12, 27, 14, 7, tzinfo=summary.KST)
    client = TestClient(app, follow_redirects=False)
    client.post("/login", data={"username": "operator", "password": PASSWORD})
    at = datetime(2026, 12, 27, 14, 5, tzinfo=summary.KST).astimezone(timezone.utc).isoformat(timespec="seconds")
    app.state.store.add_check({"at": at, "up": True, "status": 200, "ms": 200, "error": "", "cert_days": 70, "cert_error": ""})
    html = client.get("/").text
    assert len(re.findall(r"100\.0%</dd>\s*<dd class=\"basis\">점검 1회</dd>", html)) == 3
