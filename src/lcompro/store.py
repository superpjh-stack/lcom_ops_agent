"""기록 — 엘컴프로 자신의 SQLite. 운영계의 DB 와는 아무 상관이 없다.

호출마다 새 연결을 연다(웹 요청 스레드와 감시 스레드가 연결을 나누지 않는다).
시각은 전부 UTC ISO 8601(초 단위) 문자열이라 글자 순서가 곧 시간 순서다.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import rules

SCHEMA = """
create table if not exists checks (
    slot integer primary key,            -- at 의 epoch 초 // 점검 간격 — 같은 칸의 점검은 한 행뿐
    at text not null, up integer not null, status integer not null, ms integer not null,
    error text not null, cert_days integer, cert_error text not null
);
create index if not exists checks_at on checks(at);
create table if not exists incidents (
    id integer primary key, key text not null, level text not null, text text not null,
    opened_at text not null, last_seen text not null, closed_at text
);
create unique index if not exists incidents_open on incidents(key) where closed_at is null;
create table if not exists events (
    id integer primary key, at text not null, type text not null, key text not null,
    level text not null, text text not null
);
create index if not exists events_at on events(at);
create table if not exists logins (
    id integer primary key, at text not null, ip text not null, ok integer not null
);
create index if not exists logins_at on logins(at);
"""

CHECK_COLUMNS = "at, up, status, ms, error, cert_days, cert_error"
EVENT_COLUMNS = "at, type, key, level, text"
INCIDENT_COLUMNS = "key, level, text, opened_at, last_seen, closed_at"


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _check(row: sqlite3.Row) -> dict:
    return {**dict(row), "up": bool(row["up"])}


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as db:
            db.execute("pragma journal_mode=wal")
            db.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:                     # 한 블록 = 한 트랜잭션
                yield db
        finally:
            db.close()

    # ── 점검 ──
    def add_check(self, obs: dict) -> bool:
        """같은 5분 칸에 이미 행이 있으면 넣지 않는다 — 프로그램이 둘 떠도 한 행."""
        slot = int(datetime.fromisoformat(obs["at"]).timestamp()) // rules.INTERVAL_S
        with self._conn() as db:
            cur = db.execute(
                f"insert or ignore into checks (slot, {CHECK_COLUMNS}) values (?, ?, ?, ?, ?, ?, ?, ?)",
                (slot, obs["at"], int(obs["up"]), obs["status"], obs["ms"], obs["error"],
                 obs["cert_days"], obs["cert_error"]))
            return cur.rowcount == 1

    def recent_checks(self, n: int) -> list[dict]:
        with self._conn() as db:
            rows = db.execute(f"select {CHECK_COLUMNS} from checks order by slot desc limit ?", (n,)).fetchall()
        return [_check(r) for r in reversed(rows)]

    def last_check(self) -> dict | None:
        rows = self.recent_checks(1)
        return rows[0] if rows else None

    def first_check(self) -> dict | None:
        """감시를 시작한 때 — 그 전은 「감시 공백」 으로 세지 않는다."""
        with self._conn() as db:
            row = db.execute(f"select {CHECK_COLUMNS} from checks order by slot limit 1").fetchone()
        return _check(row) if row else None

    def checks_between(self, start: datetime, end: datetime) -> list[dict]:
        with self._conn() as db:
            rows = db.execute(f"select {CHECK_COLUMNS} from checks where at >= ? and at < ? order by slot",
                              (iso(start), iso(end))).fetchall()
        return [_check(r) for r in rows]

    # ── 사고 · 이벤트 ──
    def open_incidents(self) -> dict[str, dict]:
        with self._conn() as db:
            rows = db.execute("select key, level, text, opened_at, last_seen from incidents"
                              " where closed_at is null order by id").fetchall()
        return {r["key"]: dict(r) for r in rows}

    def apply(self, open_now: dict[str, dict], events: list[dict]) -> None:
        """`rules.sync` 의 결과를 사고 표와 이벤트 표에 한 트랜잭션으로 맞춘다."""
        with self._conn() as db:
            for e in events:
                db.execute(f"insert into events ({EVENT_COLUMNS}) values (?, ?, ?, ?, ?)",
                           (e["at"], e["type"], e["key"], e["level"], e["text"]))
                if e["type"] == "opened":
                    db.execute("insert into incidents (key, level, text, opened_at, last_seen) values (?, ?, ?, ?, ?)",
                               (e["key"], e["level"], e["text"], e["at"], e["at"]))
                elif e["type"] == "closed":
                    db.execute("update incidents set closed_at = ? where key = ? and closed_at is null",
                               (e["at"], e["key"]))
            for inc in open_now.values():
                db.execute("update incidents set level = ?, text = ?, last_seen = ? where key = ? and closed_at is null",
                           (inc["level"], inc["text"], inc["last_seen"], inc["key"]))

    def add_event(self, event: dict) -> None:
        with self._conn() as db:
            db.execute(f"insert into events ({EVENT_COLUMNS}) values (?, ?, ?, ?, ?)",
                       (event["at"], event["type"], event["key"], event["level"], event["text"]))

    def events_between(self, start: datetime, end: datetime) -> list[dict]:
        with self._conn() as db:
            rows = db.execute(f"select {EVENT_COLUMNS} from events where at >= ? and at < ? order by id",
                              (iso(start), iso(end))).fetchall()
        return [dict(r) for r in rows]

    def recent_events(self, n: int) -> list[dict]:
        with self._conn() as db:
            rows = db.execute(f"select {EVENT_COLUMNS} from events order by id desc limit ?", (n,)).fetchall()
        return [dict(r) for r in rows]

    def incidents(self, limit: int = 50) -> list[dict]:
        """열린 것 먼저, 그다음 최근에 닫힌 순."""
        with self._conn() as db:
            rows = db.execute(f"select {INCIDENT_COLUMNS} from incidents"
                              " order by closed_at is not null, id desc limit ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ── 로그인 시도 ──
    def add_login(self, at: str, ip: str, ok: bool) -> None:
        with self._conn() as db:
            db.execute("insert into logins (at, ip, ok) values (?, ?, ?)", (at, ip, int(ok)))

    def failed_logins_since(self, ip: str, since: datetime) -> int:
        with self._conn() as db:
            return db.execute("select count(*) from logins where ip = ? and ok = 0 and at >= ?",
                              (ip, iso(since))).fetchone()[0]

    def logins(self, limit: int = 50) -> list[dict]:
        """오래된 것 → 새 것."""
        with self._conn() as db:
            rows = db.execute("select at, ip, ok from logins order by id desc limit ?", (limit,)).fetchall()
        return [{**dict(r), "ok": bool(r["ok"])} for r in reversed(rows)]
