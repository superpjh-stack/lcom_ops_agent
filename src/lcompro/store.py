"""기록 — 엘컴에이전트 자신의 SQLite. 운영계의 DB 와는 아무 상관이 없다.

호출마다 새 연결을 연다(웹 요청 스레드와 감시 스레드가 연결을 나누지 않는다).
시각은 전부 UTC ISO 8601(초 단위) 문자열이라 글자 순서가 곧 시간 순서다.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import flow, rules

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
create table if not exists tickets (
    id integer primary key, key text unique, source text not null,
    ref text unique,                     -- 알람이면 `사고 키@열린 시각` — 같은 사고로 건을 둘 만들지 않는다
    kind text not null, title text not null, body text not null, requester text not null,
    stage text not null, resume text not null default '', attempts integer not null default 0,
    turns integer not null default 0, intent text not null default '', report text not null default '',
    outcome text not null default '', note text not null default '',
    created_at text not null, updated_at text not null, closed_at text
);
create index if not exists tickets_stage on tickets(stage);
create table if not exists steps (            -- 실행 기록 — 덧붙이기만 한다
    id integer primary key, ticket_id integer not null references tickets(id), at text not null,
    actor text not null, stage text not null, action text not null, text text not null,
    ok integer not null default 1, turn integer not null default 0,
    tokens_in integer not null default 0, tokens_out integer not null default 0, cost_usd real
);
create table if not exists tasks (            -- 처리 절차 — 건마다 걸음 하나에 한 행 (다시 표시하면 덮어쓴다)
    ticket_id integer not null references tickets(id), task text not null, state text not null,
    note text not null, by text not null, at text not null, primary key (ticket_id, task)
);
create index if not exists steps_ticket on steps(ticket_id);
create index if not exists steps_at on steps(at);
"""

TICKET_FIELDS = ("kind", "stage", "resume", "attempts", "turns", "intent", "report", "outcome", "note",
                 "updated_at", "closed_at")
CHECK_COLUMNS = "at, up, status, ms, error, cert_days, cert_error"
EVENT_COLUMNS = "at, type, key, level, text"
INCIDENT_COLUMNS = "key, level, text, opened_at, last_seen, closed_at"


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _check(row: sqlite3.Row) -> dict:
    return {**dict(row), "up": bool(row["up"])}


def _ticket(row: sqlite3.Row) -> dict:
    return {**dict(row), "report": json.loads(row["report"]) if row["report"] else ""}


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

    def login_summary(self, now: datetime) -> dict:
        from .summary import KST

        start = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
        with self._conn() as db:
            row = db.execute("select count(*) as total, coalesce(sum(ok),0) as successes "
                             "from logins where at between ? and ?", (iso(start), iso(now))).fetchone()
        return {"ok": row["successes"], "fail": row["total"] - row["successes"]}

    def logins(self, limit: int = 50) -> list[dict]:
        """오래된 것 → 새 것."""
        with self._conn() as db:
            rows = db.execute("select at, ip, ok from logins order by id desc limit ?", (limit,)).fetchall()
        return [{**dict(r), "ok": bool(r["ok"])} for r in reversed(rows)]

    # ── 요청(건) · 실행 기록 ──
    def add_ticket(self, *, source: str, kind: str, title: str, body: str, requester: str, at: str,
                   ref: str | None = None) -> dict | None:
        """새 건을 「접수」 로 넣는다. 같은 `ref`(같은 사고)가 이미 있으면 넣지 않고 None."""
        with self._conn() as db:
            try:
                cur = db.execute(
                    "insert into tickets (source, ref, kind, title, body, requester, stage, created_at, updated_at)"
                    " values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (source, ref, kind, title, body, requester, flow.RECEIVED, at, at))
            except sqlite3.IntegrityError:
                return None
            db.execute("update tickets set key = ? where id = ?", (f"LP-{cur.lastrowid}", cur.lastrowid))
        return self.ticket(f"LP-{cur.lastrowid}")

    def ticket(self, key: str) -> dict | None:
        with self._conn() as db:
            row = db.execute("select * from tickets where key = ?", (key,)).fetchone()
        return _ticket(row) if row else None

    def update_ticket(self, key: str, **fields) -> None:
        unknown = set(fields) - set(TICKET_FIELDS)
        if unknown:
            raise ValueError(f"고칠 수 없는 칸: {sorted(unknown)}")
        if "report" in fields and not isinstance(fields["report"], str):
            fields["report"] = json.dumps(fields["report"], ensure_ascii=False)
        sets = ", ".join(f"{name} = ?" for name in fields)
        with self._conn() as db:
            db.execute(f"update tickets set {sets} where key = ?", (*fields.values(), key))

    def tickets(self, *, stages: tuple[str, ...] | None = None, limit: int = 200) -> list[dict]:
        """새 것 먼저."""
        where, args = "", []
        if stages:
            where = f" where stage in ({', '.join('?' * len(stages))})"
            args = list(stages)
        with self._conn() as db:
            rows = db.execute(f"select * from tickets{where} order by id desc limit ?", (*args, limit)).fetchall()
        return [_ticket(r) for r in rows]

    def agent_queue(self) -> list[dict]:
        """에이전트가 한 턴 일할 차례인 건 — 알람이 먼저, 그다음 들어온 순."""
        marks = ", ".join("?" * len(flow.AGENT_STAGES))
        with self._conn() as db:
            rows = db.execute(f"select * from tickets where stage in ({marks}) order by source = ? desc, id",
                              (*flow.AGENT_STAGES, flow.ALARM_SOURCE)).fetchall()
        return [_ticket(r) for r in rows]

    def latest_ticket_for_incident(self, incident_key: str) -> dict | None:
        """그 사고로 만든 건 중 가장 새 것 — 닫힌 건이어도 돌려준다. 키는 글자 그대로 맞춘다."""
        prefix = incident_key + "@"
        with self._conn() as db:
            row = db.execute("select * from tickets where substr(ref, 1, ?) = ? order by id desc limit 1",
                             (len(prefix), prefix)).fetchone()
        return _ticket(row) if row else None

    def ticket_by_ref(self, ref: str) -> dict | None:
        """그 사고(`키@열린 시각`)로 만든 건."""
        with self._conn() as db:
            row = db.execute("select * from tickets where ref = ?", (ref,)).fetchone()
        return _ticket(row) if row else None

    def set_task(self, key: str, *, task: str, state: str, note: str, by: str, at: str) -> None:
        with self._conn() as db:
            db.execute("insert into tasks (ticket_id, task, state, note, by, at) select id, ?, ?, ?, ?, ? from tickets"
                       " where key = ? on conflict (ticket_id, task) do update set"
                       " state = excluded.state, note = excluded.note, by = excluded.by, at = excluded.at",
                       (task, state, note, by, at, key))

    def tasks_of(self, key: str) -> dict[str, dict]:
        """그 건에서 표시한 절차 — 걸음 키 → {state, note, by, at}."""
        with self._conn() as db:
            rows = db.execute("select k.task, k.state, k.note, k.by, k.at from tasks k join tickets t on t.id = k.ticket_id"
                              " where t.key = ?", (key,)).fetchall()
        return {r["task"]: {name: r[name] for name in ("state", "note", "by", "at")} for r in rows}

    def task_states(self) -> dict[str, dict[str, str]]:
        """모든 건의 절차 상태 — 건 키 → {걸음 키: 상태}. 관제의 유형별 흐름이 쓴다."""
        with self._conn() as db:
            rows = db.execute("select t.key, k.task, k.state from tasks k join tickets t on t.id = k.ticket_id").fetchall()
        out: dict[str, dict[str, str]] = {}
        for r in rows:
            out.setdefault(r["key"], {})[r["task"]] = r["state"]
        return out

    def add_step(self, key: str, *, at: str, actor: str, stage: str, action: str, text: str, ok: bool = True,
                 turn: int = 0, tokens_in: int = 0, tokens_out: int = 0, cost_usd: float | None = None) -> None:
        with self._conn() as db:
            db.execute(
                "insert into steps (ticket_id, at, actor, stage, action, text, ok, turn, tokens_in, tokens_out, cost_usd)"
                " select id, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? from tickets where key = ?",
                (at, actor, stage, action, text, int(ok), turn, tokens_in, tokens_out, cost_usd, key))

    def steps(self, key: str) -> list[dict]:
        with self._conn() as db:
            rows = db.execute(
                "select s.at, s.actor, s.stage, s.action, s.text, s.ok, s.turn, s.tokens_in, s.tokens_out, s.cost_usd"
                " from steps s join tickets t on t.id = s.ticket_id where t.key = ? order by s.id", (key,)).fetchall()
        return [{**dict(r), "ok": bool(r["ok"])} for r in rows]

    def usage_since(self, since: datetime) -> dict:
        """에이전트가 돈 턴 수와 AI 사용량. 비용을 적은 기록이 하나도 없으면 `cost_usd` 는 None.
        `unpriced` 는 토큰은 썼는데 단가를 몰라 비용을 못 적은 기록의 수다."""
        with self._conn() as db:
            row = db.execute(
                "select count(distinct case when turn > 0 then ticket_id || ':' || turn end) as turns,"
                " coalesce(sum(tokens_in), 0) as tokens_in, coalesce(sum(tokens_out), 0) as tokens_out,"
                " sum(cost_usd) as cost_usd,"
                " coalesce(sum(tokens_in + tokens_out > 0 and cost_usd is null), 0) as unpriced"
                " from steps where at >= ?", (iso(since),)).fetchone()
        return dict(row)
