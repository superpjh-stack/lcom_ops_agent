from datetime import date, datetime, timedelta, timezone

import pytest

from lcompro import summary

DAY = date(2026, 12, 27)


def at(h, m=0):                     # 한국 시간 12-27 h:m → UTC ISO
    return datetime(2026, 12, 27, h, m, tzinfo=summary.KST).astimezone(timezone.utc).isoformat(timespec="seconds")


def c(h, m=0, **kw):
    return {"at": at(h, m), "up": True, "status": 200, "ms": 200, "error": "", "cert_days": 70, "cert_error": "", **kw}


def test_day_is_korean_time():
    start, end = summary.day_bounds(DAY)
    assert start.isoformat() == "2026-12-26T15:00:00+00:00" and end - start == timedelta(days=1)


def test_uptime_counts_only_checks_made():
    assert summary.uptime([]) is None
    assert summary.uptime([c(0), c(0, 5), c(0, 10, up=False), c(0, 15)]) == 75.0


@pytest.mark.parametrize("last,open_now,expected", [
    (None, {}, "미수집"),
    (c(0), {"health-down": {"level": "위험"}}, "감시 공백"),          # 01:00 에 보면 00:00 점검은 낡았다
    (c(0, 55), {"health-down": {"level": "위험"}, "cert-expiry": {"level": "주의"}}, "장애"),
    (c(0, 55), {"cert-expiry": {"level": "주의"}}, "주의"),
    (c(0, 55), {}, "정상"),
])
def test_overall(last, open_now, expected):
    now = datetime(2026, 12, 27, 1, 0, tzinfo=summary.KST)
    assert summary.overall(last, open_now, now) == expected


def test_gap_minutes():
    start, end = summary.day_bounds(DAY)
    assert summary.gap_minutes([c(0, 0), c(0, 5), c(1, 0)], start, end) == 55 + 1380
    assert summary.gap_minutes([], start, end) == 1440


def test_daily_counts_and_gaps():
    checks = [c(0, 0), c(0, 5, up=False, ms=10000), c(1, 0, ms=300)]
    d = summary.daily(DAY, checks, [], {}, now=datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc))
    assert (d["checks"], d["expected"], d["failures"], d["median_ms"], d["max_ms"]) == (3, 288, 1, 250, 300)
    assert [(a.strftime("%H:%M"), b.strftime("%H:%M"), m) for a, b, m in d["gaps"]] == [
        ("00:05", "01:00", 55), ("01:00", "00:00", 1380)]
    assert d["cert_days"] == 70


def test_daily_for_today_expects_only_up_to_now():
    d = summary.daily(DAY, [c(0, 55)], [], {}, now=datetime(2026, 12, 27, 1, 0, tzinfo=summary.KST))
    assert d["expected"] == 12
    assert [(a.strftime("%H:%M"), b.strftime("%H:%M")) for a, b, _ in d["gaps"]] == [("00:00", "00:55")]


def test_daily_without_checks_has_no_numbers():
    d = summary.daily(DAY, [], [], {}, now=datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc))
    assert (d["checks"], d["median_ms"], d["cert_days"], d["cert_error"]) == (0, None, None, None)


def test_daily_for_a_future_day_expects_nothing():
    d = summary.daily(date(2026, 12, 29), [], [], {}, now=datetime(2026, 12, 27, 1, 0, tzinfo=summary.KST))
    assert (d["expected"], d["gaps"]) == (0, [])


def test_daily_incident_and_watch_error_counts():
    ev = [dict(at=at(14, 5), type="opened", key="health-down", level="위험", text="x"),
          dict(at=at(14, 15), type="closed", key="health-down", level="위험", text=""),
          dict(at=at(15, 0), type="watch-error", key="", level="주의", text="RuntimeError")]
    d = summary.daily(DAY, [c(14, 15)], ev, {"cert-expiry": {"level": "주의"}},
                      now=datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc))
    assert (d["opened"], d["closed"], d["open_now"], d["watch_errors"]) == (1, 1, 1, 1)
    assert d["events"] == ev


def test_hourly_buckets_by_korean_hour():
    rows = summary.hourly([c(13, 0, ms=100), c(13, 5, ms=300), c(14, 0, up=False, ms=9000)],
                          end=datetime(2026, 12, 27, 15, 0, tzinfo=summary.KST), hours=3)
    assert [r["failed"] for r in rows] == [0, 0, 1]
    assert [(r["label"], r["n"], r["median_ms"], r["max_ms"]) for r in rows] == [
        ("12시", 0, None, None), ("13시", 2, 200, 300), ("14시", 1, None, None)]


def test_hourly_includes_the_running_hour():
    rows = summary.hourly([c(14, 5, ms=120)], end=datetime(2026, 12, 27, 14, 7, tzinfo=summary.KST), hours=2)
    assert [(r["label"], r["n"], r["median_ms"]) for r in rows] == [("13시", 0, None), ("14시", 1, 120)]
