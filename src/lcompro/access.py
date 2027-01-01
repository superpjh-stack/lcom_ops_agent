"""접속 집계 파일만 읽는다. 웹 프로세스에 MES DB 자격증명이 필요하지 않다."""
from datetime import datetime, timedelta
import json
import re
from pathlib import Path

from .summary import KST

COUNTS = ("active", "users", "ok", "fail", "logout")


SCREENS = json.loads(Path(__file__).with_name("screens.json").read_text(encoding="utf-8"))


def top_screens(items):
    if not isinstance(items, list) or len(items) > 5:
        raise ValueError
    screens = []
    for item in items:
        if set(item) != {"screen_id", "users", "hits", "latest", "timing"}:
            raise ValueError
        key = item["screen_id"]
        timing = item["timing"]
        if not re.fullmatch(r"[A-Z]{2,5}-[0-9]{3}", key) or not re.fullmatch(r"\d\d-\d\d \d\d:\d\d", item["latest"]):
            raise ValueError
        if timing is not None and (not isinstance(timing, list) or len(timing) != 3 or not timing[0]):
            raise ValueError
        if not all(type(n) is int and n >= 0 for n in [item["users"], item["hits"], *(timing or [])]):
            raise ValueError
        screens.append(dict(**item, name=SCREENS.get(key, key)))
    return screens


def read_snapshot(path: Path, now: datetime) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        top = top_screens(raw.get("top", []))
        at = datetime.fromisoformat(raw["at"])
        if not at.tzinfo or at > now + timedelta(minutes=1) or raw["source"] not in ("운영", "개발"):
            return None
        hours = raw["hours"]
        if len(hours) != 24 or not all(isinstance(row, list) and len(row) == 3 for row in hours):
            return None
        totals = {key: raw[key] for key in COUNTS}
        if not all(type(n) is int and n >= 0 for n in [*totals.values(), *(n for row in hours for n in row)]):
            return None
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None
    at = at.astimezone(KST)
    peak = max(1, *(row[0] for row in hours))
    rows = []
    for i, (users, ok, fail) in enumerate(hours):
        hour = at - timedelta(hours=23-i)
        rows.append(dict(label=hour.strftime("%m-%d %H시"), hour=hour.hour,
                         users=users, ok=ok, fail=fail, height=round(90*users/peak, 1)))
    return dict(top=top, **totals, source=raw["source"], at=at.strftime("%m-%d %H:%M"),
                stale=now-at > timedelta(minutes=10) or now.astimezone(KST).date() != at.date(), rows=rows)
