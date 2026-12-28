"""화면 · 보고용 계산 — 순수 함수만.

기록의 시각은 UTC, 화면과 보고의 「하루」 는 한국 시간이다.
점검하지 못한 시간은 가동률에 넣지 않고 「감시 공백」 으로 따로 센다.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

from . import rules

KST = ZoneInfo("Asia/Seoul")


def _at(row: dict) -> datetime:
    return datetime.fromisoformat(row["at"])


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """한국 시간 그날 00:00 ~ 다음 날 00:00 (UTC)."""
    start = datetime.combine(day, time.min, tzinfo=KST).astimezone(timezone.utc)
    return start, start + timedelta(days=1)


def gaps(checks: list[dict], start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """`start`~`end` 안에서 점검이 STALE_S 넘게 비어 있던 구간 — 시작 전 · 사이 · 끝 뒤 포함."""
    if end <= start:
        return []
    points = [start, *(_at(c) for c in checks), end]
    return [(a, b) for a, b in zip(points, points[1:]) if (b - a).total_seconds() > rules.STALE_S]


def gap_minutes(checks: list[dict], start: datetime, end: datetime) -> int:
    return sum(int((b - a).total_seconds() // 60) for a, b in gaps(checks, start, end))


def uptime(checks: list[dict]) -> float | None:
    """성공한 점검 ÷ 실제로 한 점검 (0~100, 소수 한 자리 내림 — 실패가 하나라도 있으면 100.0 이 아니다)."""
    if not checks:
        return None
    return math.floor(1000 * sum(1 for c in checks if c["up"]) / len(checks)) / 10


def overall(last: dict | None, open_now: dict[str, dict], now: datetime) -> str:
    if last is None:
        return "미수집"
    if (now - _at(last)).total_seconds() > rules.STALE_S:
        return "감시 공백"
    if any(i["level"] == rules.DANGER for i in open_now.values()):
        return "장애"
    return "주의" if open_now else "정상"


def _timing(checks: list[dict]) -> tuple[int | None, int | None]:
    ms = [c["ms"] for c in checks if c["up"]]
    return (round(median(ms)), max(ms)) if ms else (None, None)


def hourly(checks: list[dict], end: datetime, hours: int = 24) -> list[dict]:
    """한국 시간 시각별 응답 시간 — `end` 가 든 시각까지 `hours` 칸. 성공한 점검이 없으면 값이 없다."""
    last = (end - timedelta(microseconds=1)).astimezone(KST).replace(minute=0, second=0, microsecond=0)
    rows = []
    for i in range(hours - 1, -1, -1):
        start = last - timedelta(hours=i)
        bucket = [c for c in checks if start <= _at(c) < start + timedelta(hours=1)]
        median_ms, max_ms = _timing(bucket)
        rows.append({"label": f"{start.hour}시", "n": len(bucket), "failed": sum(not c["up"] for c in bucket), "median_ms": median_ms, "max_ms": max_ms})
    return rows


def daily(day: date, checks: list[dict], events: list[dict], open_now: dict[str, dict], *, now: datetime) -> dict:
    """그날의 보고 한 장. `checks` · `events` 는 그날 것만(시간순), `open_now` 는 지금 열린 사고."""
    start, end = day_bounds(day)
    until = max(start, min(end, now))        # 오늘이면 지금까지만, 아직 오지 않은 날이면 0
    median_ms, max_ms = _timing(checks)
    last = checks[-1] if checks else None
    return {
        "day": day,
        "checks": len(checks),
        "expected": math.ceil((until - start).total_seconds() / rules.INTERVAL_S),   # 시작된 5분 칸 수
        "failures": sum(1 for c in checks if not c["up"]),
        "median_ms": median_ms,
        "max_ms": max_ms,
        "gaps": [(a.astimezone(KST), b.astimezone(KST), int((b - a).total_seconds() // 60))
                 for a, b in gaps(checks, start, until)],
        "opened": sum(1 for e in events if e["type"] == "opened"),
        "closed": sum(1 for e in events if e["type"] == "closed"),
        "open_now": len(open_now),
        "events": events,
        "cert_days": last["cert_days"] if last else None,
        "cert_error": last["cert_error"] if last else None,
        "watch_errors": sum(1 for e in events if e["type"] == "watch-error"),
    }
