"""에이전트 — 건마다 하나. 일이 생길 때만 깨어나 한 턴(한 단계) 일하고 다시 잔다.

상태는 전부 기록(SQLite)에 있다 — 프로그램이 죽었다 살아나도 `run_ready` 가 남은 건을 이어받는다.
한 턴이 한 일은 실행 기록(`steps`)에 전부 남는다. 실패도 남고, 세 번 실패하면 멈춰 사람을 기다린다.

  접수 ─(턴)→ 의도 확인 ─(사람: 승인)→ 분석 ─(턴)→ 사람 처리 ─(사람: 닫기)→ 완료
   └ 알람에서 온 장애 건은 의도 확인 없이 바로 분석으로 간다.
"""
from __future__ import annotations

import sys
import threading
import traceback
from collections.abc import Callable
from datetime import datetime, timezone

from . import analyst, flow, triage
from .knowledge import Knowledge
from .store import Store, iso

AGENT, PERSON, WATCH = "에이전트", "사람", "감시"
IDLE_S = 60.0           # 깨우는 사람이 없어도 이 간격으로 남은 건을 살핀다
RECOVER = "recover"     # 장애 건의 「해소 확인」 — 사고가 닫히면 감시가 채우는 걸음


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── 들어오는 문 둘: 사람의 요청 · 감시의 알람 ──
def open_request(store: Store, *, title: str, body: str, kind: str, requester: str, now: datetime) -> dict:
    """요청을 접수한다. `kind` 가 비면 에이전트가 분류한다."""
    if kind and kind not in flow.REQUEST_KINDS:
        raise flow.NotAllowed(f"없는 유형: {kind}")
    ticket = store.add_ticket(source=flow.REQUEST, kind=kind, title=title, body=body, requester=requester, at=iso(now))
    store.add_step(ticket["key"], at=iso(now), actor=PERSON, stage=flow.RECEIVED, action="요청 접수",
                   text=f"{requester} — 유형: {kind or '자동 분류'}")
    return ticket


def _open_alarm(store: Store, *, key: str, level: str, text: str, at: str, why: str) -> str | None:
    """사고 하나에 장애 건 하나 — 같은 사고(`키@열린 시각`)로는 둘 만들지 않는다. 만들었으면 건의 키."""
    ticket = store.add_ticket(source=flow.ALARM_SOURCE, kind=flow.ALARM, requester=WATCH, at=at,
                              title=f"[{level}] {key} — {text}", body="", ref=f"{key}@{at}")
    if ticket is None:
        return None
    store.add_step(ticket["key"], at=at, actor=WATCH, stage=flow.RECEIVED, action="알람 접수", text=why)
    return ticket["key"]


def on_events(store: Store, events: list[dict]) -> list[str]:
    """감시가 낸 사고 이벤트를 받는다 — 열리면 장애 건을 만들고, 닫히면 그 건에 적는다. 만든 건의 키를 돌려준다."""
    made = []
    for e in events:
        if e["type"] == "opened":
            key = _open_alarm(store, key=e["key"], level=e["level"], text=e["text"], at=e["at"],
                              why=f"사고 {e['key']} 가 열렸다")
            if key:
                made.append(key)
        elif e["type"] in ("closed", "level"):
            ticket = store.latest_ticket_for_incident(e["key"])      # 같은 사고가 다시 열렸으면 가장 새 건에 적는다
            if ticket:
                closed, done = e["type"] == "closed", ticket["stage"] == flow.DONE
                store.add_step(ticket["key"], at=e["at"], actor=WATCH, stage=ticket["stage"],
                               action="사고 해소" if closed else "사고 수준 변경",
                               text=("감시가 사고를 닫았다" + ("" if done else " — 건은 사람이 닫는다")) if closed
                               else f"[{e['level']}] {e['text']}")
                if closed and not done:                  # 절차의 「해소 확인」 은 감시가 본 것으로 채운다
                    store.set_task(ticket["key"], task=RECOVER, state=flow.DID, note="감시가 사고를 닫았다",
                                   by=WATCH, at=e["at"])
    return made


def reconcile(store: Store) -> list[str]:
    """열린 사고마다 장애 건이 있는지 맞춘다 — 없으면 만든다. 만든 건의 키를 돌려준다.

    사고는 기록됐는데 건을 만들기 전에 프로그램이 죽었거나, 에이전트가 생기기 전부터 열려 있던 사고가 여기서 메워진다.
    """
    made = []
    for incident in store.open_incidents().values():
        key = _open_alarm(store, key=incident["key"], level=incident["level"], text=incident["text"],
                          at=incident["opened_at"], why=f"사고 {incident['key']} 가 열려 있는데 건이 없어 만들었다")
        if key:
            made.append(key)
    return made


# ── 한 턴 ──
def _classify(store: Store, t: dict, at: str, turn_no: int) -> None:
    step = dict(at=at, actor=AGENT, stage=flow.RECEIVED, turn=turn_no)
    if t["source"] == flow.ALARM_SOURCE:
        store.add_step(t["key"], action="분류", text="알람에서 온 장애 건 — 의도 확인 없이 바로 1차 분석한다", **step)
        store.update_ticket(t["key"], stage=flow.ANALYSIS, attempts=0, turns=turn_no, updated_at=at)
        return
    if t["kind"]:
        kind, why = t["kind"], "요청자가 고른 유형이다"
    else:
        kind, words = triage.classify(t["title"], t["body"])
        why = f"문장에 든 낱말: {', '.join(words)}" if words else "맞는 낱말이 없어 기본값으로 두었다"
    intent = (f"유형을 「{kind}」 (으)로 보았다 — {why}. 승인하면 읽기 전용으로 분석한다(운영 시스템에 쓰지 않는다). "
              f"지금 이 유형에서 사람이 할 일: {flow.KINDS[kind].now_human}.")
    store.add_step(t["key"], action="분류", text=f"{kind} — {why}", **step)
    store.add_step(t["key"], action="의도 확인 요청", text=intent, **step)
    store.update_ticket(t["key"], kind=kind, intent=intent, stage=flow.INTENT, attempts=0, turns=turn_no, updated_at=at)


def _analyse(store: Store, t: dict, now: datetime, turn_no: int, knowledge: Knowledge, ai) -> None:
    at = iso(now)
    result = analyst.analyze(store, t, now, knowledge=knowledge, ai=ai)
    for line in result.log:
        store.add_step(t["key"], at=at, actor=AGENT, stage=flow.ANALYSIS, turn=turn_no, **line)
    store.add_step(t["key"], at=at, actor=AGENT, stage=flow.ANALYSIS, turn=turn_no, action="분석 리포트 첨부",
                   text=result.report["mode"])
    store.update_ticket(t["key"], report=result.report, stage=flow.HUMAN, attempts=0, turns=turn_no, updated_at=at)


def turn(store: Store, key: str, *, now: datetime, knowledge: Knowledge, ai=None) -> None:
    """건 하나를 깨워 지금 단계의 일을 하고 다음 단계로 넘긴다. 실패하면 기록하고, 세 번째에는 멈춘다."""
    t = store.ticket(key)
    if t is None or t["stage"] not in flow.AGENT_STAGES:
        return
    at, turn_no = iso(now), t["turns"] + 1
    try:
        if t["stage"] == flow.RECEIVED:
            _classify(store, t, at, turn_no)
        else:
            _analyse(store, t, now, turn_no, knowledge, ai)
    except Exception as exc:  # noqa: BLE001 — 어떤 실패도 기록에 남기고 사람에게 넘긴다
        traceback.print_exc(file=sys.stderr)
        attempts = t["attempts"] + 1
        stuck = attempts >= flow.MAX_ATTEMPTS
        store.add_step(key, at=at, actor=AGENT, stage=t["stage"], turn=turn_no, ok=False, action="턴 실패",
                       text=f"{type(exc).__name__} — {attempts}번째" + (" · 멈추고 사람을 기다린다" if stuck else ""))
        store.update_ticket(key, attempts=attempts, turns=turn_no, updated_at=at,
                            **({"stage": flow.STUCK, "resume": t["stage"]} if stuck else {}))


def run_ready(store: Store, *, knowledge: Knowledge, ai=None, now: Callable[[], datetime] = _utcnow,
              limit: int = 50) -> int:
    """에이전트 차례인 건이 없어질 때까지(또는 `limit` 턴까지) 한 턴씩 돈다. 돈 턴 수를 돌려준다."""
    done = 0
    while done < limit:
        queue = store.agent_queue()
        if not queue:
            break
        turn(store, queue[0]["key"], now=now(), knowledge=knowledge, ai=ai)
        done += 1
    return done


# ── 사람의 결정 ──
def _need(store: Store, key: str, stage: str, doing: str) -> dict:
    t = store.ticket(key)
    if t is None:
        raise flow.NotAllowed("없는 건이다")
    if t["stage"] != stage:
        raise flow.NotAllowed(f"지금은 「{t['stage']}」 단계라 {doing} 수 없다")
    return t


def decide_intent(store: Store, key: str, *, approve: bool, kind: str | None, note: str, by: str, now: datetime) -> None:
    """의도 확인 — 승인(유형을 고칠 수 있다)하면 분석으로, 반려하면 닫는다."""
    t = _need(store, key, flow.INTENT, "의도를 확인할")
    at = iso(now)
    if not approve:
        store.add_step(key, at=at, actor=PERSON, stage=flow.INTENT, action="반려", text=f"{by}" + (f" — {note}" if note else ""))
        store.update_ticket(key, stage=flow.DONE, outcome="반려", note=note, updated_at=at, closed_at=at)
        return
    kind = kind or t["kind"]
    if kind not in flow.REQUEST_KINDS:
        raise flow.NotAllowed(f"없는 유형: {kind}")
    changed = f" · 유형을 「{t['kind']}」 에서 「{kind}」 (으)로 고침" if kind != t["kind"] else ""
    store.add_step(key, at=at, actor=PERSON, stage=flow.INTENT, action="의도 승인", text=f"{by}{changed}")
    store.update_ticket(key, kind=kind, stage=flow.ANALYSIS, attempts=0, updated_at=at)


def check_task(store: Store, key: str, *, task: str, state: str, note: str, by: str, now: datetime) -> None:
    """처리 절차의 한 걸음을 「함」 또는 「건너뜀」 으로 표시한다 — 사람이 처리하는 단계에서만."""
    t = _need(store, key, flow.HUMAN, "절차를 표시할")
    found = next((x for x in flow.KINDS[t["kind"]].tasks if x.key == task), None)
    if found is None:
        raise flow.NotAllowed(f"「{t['kind']}」 에 없는 절차다: {task}")
    if state not in flow.TASK_STATES:
        raise flow.NotAllowed(f"절차는 {' 또는 '.join(flow.TASK_STATES)} 으로 표시한다")
    at = iso(now)
    store.set_task(key, task=task, state=state, note=note, by=by, at=at)
    store.add_step(key, at=at, actor=PERSON, stage=flow.HUMAN, action="절차 확인",
                   text=f"{by} — {found.name} — {state}" + (f": {note}" if note else ""))
    store.update_ticket(key, updated_at=at)


def close(store: Store, key: str, *, outcome: str, note: str, by: str, now: datetime) -> None:
    """분석을 본 사람이 처리 결과를 적고 닫는다. 적은 결과는 다음 분석의 「비슷한 과거 요청」 이 된다.

    절차가 남아 있어도 닫을 수 있다 — 다만 「처리함」 으로 닫으면 어느 절차를 확인하지 않았는지가 기록에 남는다.
    """
    t = _need(store, key, flow.HUMAN, "닫을")
    if outcome not in flow.OUTCOMES:
        raise flow.NotAllowed(f"처리 결과는 {' · '.join(flow.OUTCOMES)} 중 하나다")
    at = iso(now)
    left = flow.tasks_left(t["kind"], {k: v["state"] for k, v in store.tasks_of(key).items()})
    if outcome == flow.OUTCOMES[0] and left:
        total = sum(1 for x in flow.KINDS[t["kind"]].tasks if not x.optional)
        note_left = f" · 절차 {total}개 중 {len(left)}개 {flow.LEFT} ({', '.join(x.name for x in left)})"
    else:
        note_left = ""
    store.add_step(key, at=at, actor=PERSON, stage=flow.HUMAN, action="닫기",
                   text=f"{by} — {outcome}" + (f": {note}" if note else "") + note_left)
    store.update_ticket(key, stage=flow.DONE, outcome=outcome, note=note, updated_at=at, closed_at=at)


def retry(store: Store, key: str, *, by: str, now: datetime) -> None:
    """멈춘 건을 멈춘 단계부터 다시 시킨다."""
    t = _need(store, key, flow.STUCK, "다시 시킬")
    at = iso(now)
    store.add_step(key, at=at, actor=PERSON, stage=flow.STUCK, action="다시 시키기", text=f"{by} — 「{t['resume']}」 부터")
    store.update_ticket(key, stage=t["resume"], resume="", attempts=0, updated_at=at)


# ── 일꾼 스레드 — 평소에는 자고, 깨우면(`kick`) 남은 건을 다 돌고 다시 잔다 ──
class Worker:
    def __init__(self, store: Store, *, knowledge: Knowledge, ai=None, idle: float = IDLE_S):
        self.store, self.knowledge, self.ai, self.idle = store, knowledge, ai, idle
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._loop, name="lcompro-agent", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def kick(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=5)

    def alive(self) -> bool:
        return self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                run_ready(self.store, knowledge=self.knowledge, ai=self.ai)
            except Exception:  # noqa: BLE001 — 한 바퀴의 실패로 일꾼을 멈추지 않는다
                traceback.print_exc(file=sys.stderr)
            self._wake.wait(self.idle)
            self._wake.clear()
