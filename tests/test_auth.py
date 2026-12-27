from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from lcompro.settings import Settings
from lcompro.web import create_app

PASSWORD = "correct-horse-1"


def make_cfg(tmp_path, **kw):
    base = dict(target_base="http://127.0.0.1:9", admin_user="operator", admin_password=PASSWORD,
                session_secret="s" * 32, db_path=tmp_path / "l.db", env="dev", watch=False)
    return Settings(**{**base, **kw})


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(make_cfg(tmp_path)), follow_redirects=False)


def test_health_is_public_and_says_watch_is_off(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json() == {"ok": True, "watch": "꺼짐"}


def test_protected_page_redirects_to_login(client):
    r = client.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_then_logout(client):
    r = client.post("/login", data={"username": "operator", "password": PASSWORD})
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.get("/").status_code == 200
    assert client.post("/logout").status_code == 303
    assert client.get("/").status_code == 303


def test_wrong_password_is_401_and_does_not_say_which(client):
    r = client.post("/login", data={"username": "operator", "password": "nope"})
    assert r.status_code == 401 and "아이디 또는 비밀번호가 맞지 않습니다" in r.text
    r = client.post("/login", data={"username": "someone", "password": PASSWORD})
    assert r.status_code == 401 and "아이디 또는 비밀번호가 맞지 않습니다" in r.text
    assert client.get("/").status_code == 303


def test_empty_login_form_is_401_not_a_server_error(client):
    assert client.post("/login", data={}).status_code == 401


def test_five_failures_lock_even_the_right_password(client):
    for _ in range(5):
        client.post("/login", data={"username": "operator", "password": "nope"})
    r = client.post("/login", data={"username": "operator", "password": PASSWORD})
    assert r.status_code == 429 and "잠시 뒤 다시 시도하세요" in r.text
    assert client.get("/").status_code == 303


def test_lock_ends_after_fifteen_minutes(tmp_path):
    app = create_app(make_cfg(tmp_path))
    client = TestClient(app, follow_redirects=False)
    t0 = datetime(2026, 12, 27, 5, 0, tzinfo=timezone.utc)
    app.state.clock = lambda: t0
    for _ in range(5):
        client.post("/login", data={"username": "operator", "password": "nope"})
    app.state.clock = lambda: t0 + timedelta(minutes=16)
    assert client.post("/login", data={"username": "operator", "password": PASSWORD}).status_code == 303


def test_every_attempt_is_recorded(tmp_path):
    app = create_app(make_cfg(tmp_path))
    client = TestClient(app, follow_redirects=False)
    client.post("/login", data={"username": "operator", "password": "nope"})
    client.post("/login", data={"username": "operator", "password": PASSWORD})
    assert [row["ok"] for row in app.state.store.logins()] == [False, True]


def test_security_headers_and_no_api_docs(client):
    r = client.get("/login")
    assert r.status_code == 200
    assert r.headers["x-frame-options"] == "DENY" and "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_health_says_nothing_about_the_target(client):
    assert set(client.get("/health").json()) == {"ok", "watch"}


def test_health_is_503_when_the_watch_has_stopped(tmp_path):
    # with 없이 쓰면 lifespan 이 돌지 않아 감시 스레드가 뜨지 않는다 — 「켜져 있어야 하는데 멈춘」 상태
    app = create_app(make_cfg(tmp_path, watch=True))
    app.state.started_at = datetime.now(timezone.utc) - timedelta(hours=1)
    r = TestClient(app).get("/health")
    assert r.status_code == 503 and r.json() == {"ok": False, "watch": "멈춤"}


def test_health_is_ok_right_after_start_before_the_first_check(tmp_path):
    app = create_app(make_cfg(tmp_path, watch=True))
    r = TestClient(app).get("/health")
    assert r.status_code == 200 and r.json() == {"ok": True, "watch": "정상"}
