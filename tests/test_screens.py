import re
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from lcompro import rules, summary
from lcompro.web import create_app
from tests.test_auth import PASSWORD, make_cfg

NOW = datetime(2026, 12, 27, 14, 7, tzinfo=summary.KST)


def at(h, m=0):
    return datetime(2026, 12, 27, h, m, tzinfo=summary.KST).astimezone(timezone.utc).isoformat(timespec="seconds")


def c(h, m=0, **kw):
    return {"at": at(h, m), "up": True, "status": 200, "ms": 200, "error": "", "cert_days": 70, "cert_error": "", **kw}


@pytest.fixture
def app_at(tmp_path):
    app = create_app(make_cfg(tmp_path))
    app.state.clock = lambda: NOW
    client = TestClient(app, follow_redirects=False)
    assert client.post("/login", data={"username": "operator", "password": PASSWORD}).status_code == 303
    return client, app.state.store


def open_incident(store, finding, when):
    o, e = rules.sync(store.open_incidents(), [finding], when)
    store.apply(o, e)


def test_empty_state_shows_misujip_not_normal(app_at):
    client, store = app_at
    html = client.get("/").text
    assert "미수집 — 아직 점검 기록이 없다" in html and "정상 운영 중" not in html


def test_normal_state(app_at):
    client, store = app_at
    for check in (c(13, 55), c(14, 0), c(14, 5)):
        store.add_check(check)
    html = client.get("/").text
    assert "정상 운영 중" in html and "14:05" in html and "70일 남음" in html
    assert "미수집 (MES 운영 창구 없음 — 2단계)" in html
    assert "<svg" in html and "<table" in html and "<script" not in html
    assert "100.0%" in html and "대상: 엘컴화인 MES 운영계" in html


def test_target_address_is_never_shown(app_at):
    client, store = app_at
    store.add_check(c(14, 5))
    for path in ("/", "/incidents", "/reports/2026-12-27"):
        assert "127.0.0.1" not in client.get(path).text


def test_stale_watch_shows_gap_even_with_an_open_incident(app_at):
    client, store = app_at
    store.add_check(c(9, 0, up=False, status=503, error="status"))
    open_incident(store, rules.Finding("health-down", "위험", "/health 503"), at(9, 0))
    html = client.get("/").text
    assert "감시 공백 — 점검이 멈췄다" in html and "정상 운영 중" not in html and "장애" not in html
    assert "열림 [위험] health-down" in html


def test_open_danger_incident_shows_outage(app_at):
    client, store = app_at
    store.add_check(c(14, 5, up=False, status=503, error="status"))
    open_incident(store, rules.Finding("health-down", "위험", "/health 503"), at(14, 5))
    assert "장애" in client.get("/").text
    inc = client.get("/incidents").text
    assert "health-down" in inc and "/health 503" in inc and "열린 사고 없음" not in inc


def test_failed_cert_check_is_shown_as_failed(app_at):
    client, store = app_at
    store.add_check(c(14, 5, cert_days=None, cert_error="tls"))
    assert "확인 실패 (tls)" in client.get("/").text


def test_chart_and_table_carry_the_same_values(app_at):
    client, store = app_at
    store.add_check(c(13, 0, ms=100)); store.add_check(c(13, 5, ms=300)); store.add_check(c(14, 5, ms=120))
    html = client.get("/").text
    row = re.search(r"<tr>\s*<th[^>]*>13시</th>\s*<td>2</td>\s*<td>200</td>\s*<td>300</td>", html)
    assert row, "표에 13시 · 점검 2 · 중앙값 200 · 최대 300 행이 있어야 한다"
    assert re.search(r'<circle[^>]*data-hour="13시"[^>]*data-ms="200"', html)
    assert re.search(r'<circle[^>]*data-hour="14시"[^>]*data-ms="120"', html)
    assert 'data-hour="12시"' not in html                    # 값 없는 시각에는 점이 없다


def test_incidents_page_without_anything(app_at):
    client, _ = app_at
    html = client.get("/incidents").text
    assert "열린 사고 없음" in html and "/reports/2026-12-27" in html and "/reports/2026-11-28" in html
    assert "/reports/2026-11-27" not in html


def test_incident_history_shows_duration(app_at):
    client, store = app_at
    f = rules.Finding("health-down", "위험", "/health 2회 연속 실패 (timeout)")
    open_incident(store, f, at(3, 0))
    o, e = rules.sync(store.open_incidents(), [], at(3, 10)); store.apply(o, e)
    html = client.get("/incidents").text
    assert "03:00" in html and "03:10" in html and "10분" in html and "열린 사고 없음" in html


def test_report_page(app_at):
    client, store = app_at
    store.add_check(c(0, 0)); store.add_check(c(0, 5, up=False, ms=10000)); store.add_check(c(1, 0, ms=300))
    html = client.get("/reports/2026-12-27").text
    assert "점검 3회 / 기대 170회" in html and "실패 1회" in html and "00:05~01:00 (55분)" in html
    assert "미수집 (MES 운영 창구 없음 — 2단계)" in html and "감시 오류" not in html
    assert "점검 기록 없음 — 감시가 돌지 않았다" in client.get("/reports/2026-12-26").text
    assert client.get("/reports/not-a-date").status_code == 404
    assert client.get("/reports/2026-13-45").status_code == 404


def test_report_shows_watch_errors_when_any(app_at):
    client, store = app_at
    store.add_check(c(1, 0))
    store.add_event({"at": at(2, 0), "type": "watch-error", "key": "", "level": "주의", "text": "RuntimeError"})
    assert "감시 오류 1건" in client.get("/reports/2026-12-27").text


def test_screens_need_login(tmp_path):
    anon = TestClient(create_app(make_cfg(tmp_path)), follow_redirects=False)
    for path in ("/", "/incidents", "/reports/2026-12-27"):
        assert anon.get(path).status_code == 303
