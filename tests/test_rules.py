from datetime import datetime, timedelta, timezone

import pytest

from lcompro import rules

T0 = datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)


def obs(minute, **kw):
    base = {"at": (T0 + timedelta(minutes=minute)).isoformat(timespec="seconds"), "up": True, "status": 200,
            "ms": 250, "error": "", "cert_days": 70, "cert_error": ""}
    return {**base, **kw}


def keys(history):
    return {(f.key, f.level) for f in rules.evaluate(history)}


def test_empty_history_has_no_findings():
    assert rules.evaluate([]) == []


def test_one_failure_is_not_an_incident():
    assert keys([obs(0), obs(5, up=False, status=0, error="connect")]) == set()


def test_two_consecutive_failures_open_health_down():
    h = [obs(0, up=False, status=0, error="timeout"), obs(5, up=False, status=0, error="timeout")]
    assert keys(h) == {("health-down", "위험")}


def test_single_503_opens_health_down():
    assert keys([obs(0), obs(5, up=False, status=503, error="status")]) == {("health-down", "위험")}


def test_stale_failure_does_not_count_as_consecutive():
    h = [obs(0, up=False, status=0, error="connect"), obs(3 * 24 * 60, up=False, status=0, error="connect")]
    assert keys(h) == set()


def test_three_slow_in_a_row_open_health_slow():
    assert keys([obs(0, ms=3001), obs(5, ms=4000), obs(10, ms=3500)]) == {("health-slow", "주의")}
    assert keys([obs(0, ms=250), obs(5, ms=4000), obs(10, ms=3500)]) == set()
    assert keys([obs(0, ms=3000), obs(5, ms=3000), obs(10, ms=3000)]) == set()


@pytest.mark.parametrize("days,expected", [(22, set()), (21, {("cert-expiry", "주의")}),
                                          (8, {("cert-expiry", "주의")}), (7, {("cert-expiry", "위험")}),
                                          (-1, {("cert-expiry", "위험")})])
def test_cert_expiry_levels(days, expected):
    assert keys([obs(0, cert_days=days)]) == expected


def test_cert_check_failed_needs_two_in_a_row():
    bad = dict(cert_days=None, cert_error="tls")
    assert keys([obs(0), obs(5, **bad)]) == set()
    assert keys([obs(0, **bad), obs(5, **bad)]) == {("cert-check-failed", "주의")}


def test_plain_http_without_cert_is_not_a_failure():
    assert keys([obs(0, cert_days=None), obs(5, cert_days=None)]) == set()


def test_finding_text_is_a_readable_line():
    down = rules.evaluate([obs(0, up=False, status=0, error="connect"), obs(5, up=False, status=0, error="connect")])
    assert down[0].text == "/health 2회 연속 실패 (connect)"
    assert rules.evaluate([obs(0, cert_days=6)])[0].text == "인증서 만료까지 6일"


def test_sync_opens_keeps_escalates_and_closes():
    warn = rules.Finding("cert-expiry", "주의", "인증서 만료까지 20일")
    crit = rules.Finding("cert-expiry", "위험", "인증서 만료까지 7일")
    open1, ev1 = rules.sync({}, [warn], "t1")
    assert [e["type"] for e in ev1] == ["opened"] and open1["cert-expiry"]["opened_at"] == "t1"
    open2, ev2 = rules.sync(open1, [warn], "t2")
    assert ev2 == [] and open2["cert-expiry"]["last_seen"] == "t2" and open2["cert-expiry"]["opened_at"] == "t1"
    open3, ev3 = rules.sync(open2, [crit], "t3")
    assert [(e["type"], e["level"]) for e in ev3] == [("level", "위험")] and open3["cert-expiry"]["level"] == "위험"
    open4, ev4 = rules.sync(open3, [], "t4")
    assert open4 == {} and [(e["type"], e["key"]) for e in ev4] == [("closed", "cert-expiry")]
    assert open1["cert-expiry"]["last_seen"] == "t1"   # 입력을 고치지 않는다
