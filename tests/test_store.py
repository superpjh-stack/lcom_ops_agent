from datetime import datetime, timedelta, timezone

from lcompro import rules
from lcompro.store import Store


def ob(at, **kw):
    return {"at": at, "up": True, "status": 200, "ms": 250, "error": "", "cert_days": 70, "cert_error": "", **kw}


def test_one_row_per_five_minute_slot(tmp_path):
    s = Store(tmp_path / "l.db")
    assert s.add_check(ob("2026-12-27T00:00:10+00:00")) is True
    assert s.add_check(ob("2026-12-27T00:04:59+00:00", up=False)) is False     # 같은 칸
    assert s.add_check(ob("2026-12-27T00:05:00+00:00")) is True
    assert [c["up"] for c in s.recent_checks(5)] == [True, True]
    assert s.last_check()["at"] == "2026-12-27T00:05:00+00:00"
    assert s.recent_checks(5)[0]["cert_days"] == 70 and isinstance(s.recent_checks(5)[0]["up"], bool)


def test_check_round_trips_every_field(tmp_path):
    s = Store(tmp_path / "l.db")
    row = ob("2026-12-27T00:00:00+00:00", up=False, status=0, ms=10000, error="timeout", cert_days=None, cert_error="tls")
    s.add_check(row)
    assert s.last_check() == row


def test_empty_store(tmp_path):
    s = Store(tmp_path / "sub" / "l.db")            # 폴더가 없어도 만든다
    assert s.last_check() is None and s.recent_checks(3) == [] and s.open_incidents() == {} and s.incidents() == []


def test_checks_between_is_half_open(tmp_path):
    s = Store(tmp_path / "l.db")
    for at in ("2026-12-26T14:55:00+00:00", "2026-12-26T15:00:00+00:00", "2026-12-27T15:00:00+00:00"):
        s.add_check(ob(at))
    start = datetime(2026, 12, 26, 15, tzinfo=timezone.utc)
    assert [c["at"] for c in s.checks_between(start, start + timedelta(days=1))] == ["2026-12-26T15:00:00+00:00"]


def test_apply_opens_and_closes_incidents(tmp_path):
    s = Store(tmp_path / "l.db")
    f = rules.Finding("health-down", "위험", "/health 2회 연속 실패 (timeout)")
    open1, ev1 = rules.sync({}, [f], "2026-12-27T00:05:00+00:00")
    s.apply(open1, ev1)
    assert list(s.open_incidents()) == ["health-down"]
    open2, ev2 = rules.sync(s.open_incidents(), [], "2026-12-27T00:15:00+00:00")
    s.apply(open2, ev2)
    assert s.open_incidents() == {}
    row = s.incidents()[0]
    assert (row["key"], row["opened_at"], row["closed_at"]) == (
        "health-down", "2026-12-27T00:05:00+00:00", "2026-12-27T00:15:00+00:00")
    assert [e["type"] for e in s.recent_events(10)] == ["closed", "opened"]


def test_apply_keeps_last_seen_and_level_current(tmp_path):
    s = Store(tmp_path / "l.db")
    warn = rules.Finding("cert-expiry", "주의", "인증서 만료까지 20일")
    crit = rules.Finding("cert-expiry", "위험", "인증서 만료까지 7일")
    for at, f in (("t1", warn), ("t2", warn), ("t3", crit)):
        o, e = rules.sync(s.open_incidents(), [f], at)
        s.apply(o, e)
    inc = s.open_incidents()["cert-expiry"]
    assert (inc["level"], inc["text"], inc["opened_at"], inc["last_seen"]) == ("위험", "인증서 만료까지 7일", "t1", "t3")
    assert len(s.incidents()) == 1


def test_same_key_can_reopen_as_a_new_incident(tmp_path):
    s = Store(tmp_path / "l.db")
    f = rules.Finding("health-down", "위험", "x")
    for at, findings in (("t1", [f]), ("t2", []), ("t3", [f])):
        o, e = rules.sync(s.open_incidents(), findings, at)
        s.apply(o, e)
    assert len(s.incidents()) == 2 and s.incidents()[0]["closed_at"] is None


def test_events_between(tmp_path):
    s = Store(tmp_path / "l.db")
    for at in ("2026-12-26T14:59:59+00:00", "2026-12-26T15:00:00+00:00"):
        s.add_event({"at": at, "type": "watch-error", "key": "", "level": "주의", "text": "RuntimeError"})
    start = datetime(2026, 12, 26, 15, tzinfo=timezone.utc)
    assert [e["at"] for e in s.events_between(start, start + timedelta(days=1))] == ["2026-12-26T15:00:00+00:00"]
