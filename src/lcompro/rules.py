"""판정 — 관측 기록에서 사고를 찾고, 열린 사고를 열고 닫는다. I/O 없는 순수 함수만.

기준 수치는 가설이다(설계 §7.1). 2주 운영해 본 값으로 이 상수만 고친다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

INTERVAL_S = 300        # 점검 간격
STALE_S = 900           # 이보다 떨어진 관측은 「연속」 으로 잇지 않는다 · 이보다 오래 점검이 없으면 감시 공백
SLOW_MS = 3000
CERT_WARN_DAYS = 21
CERT_CRIT_DAYS = 7

DANGER, WARN = "위험", "주의"


@dataclass(frozen=True, slots=True)
class Finding:
    key: str
    level: str
    text: str


@dataclass(frozen=True, slots=True)
class Watch:
    """감시 항목 하나 — 화면과 문서가 이 목록을 그대로 보여 준다. 기준 문장은 위 상수에서 만든다."""
    key: str
    name: str
    looks_at: str       # 무엇을 보는가
    basis: str          # 언제 사고가 되는가
    level: str
    runbook: str        # 지식 폴더 안의 경로


GAP = "watch-gap"       # 사고가 아니라 상태다 — 감시가 멈췄으니 사고를 열 주체가 없다. 화면이 「감시 공백」 으로 보인다
CATALOG = (
    Watch("health-down", "서비스 생존", "/health 가 정상으로 답하는가", "503 이면 바로 · 그 밖의 실패는 2회 연속",
          DANGER, "runbooks/health-down.md"),
    Watch("health-slow", "응답 시간", "/health 의 응답 시간", f"성공한 점검 3회 연속 {SLOW_MS // 1000}초 초과",
          WARN, "runbooks/health-slow.md"),
    Watch("cert-expiry", "인증서 만료", "TLS 인증서의 남은 날", f"{CERT_WARN_DAYS}일 이하 주의 · {CERT_CRIT_DAYS}일 이하 위험",
          f"{WARN} · {DANGER}", "runbooks/cert-expiry.md"),
    Watch("cert-check-failed", "인증서 확인", "인증서를 읽어 낼 수 있는가", "서비스는 답하는데 확인이 2회 연속 실패",
          WARN, "runbooks/cert-check-failed.md"),
    Watch(GAP, "감시 자체", "엘컴에이전트의 점검이 돌고 있는가", f"{STALE_S // 60}분 넘게 점검이 없으면 감시 공백",
          "감시 공백", "runbooks/watch-gap.md"),
)


def _run(history: list[dict]) -> list[dict]:
    """방금 관측에서 거슬러 올라가며 앞뒤 간격이 STALE_S 이하인 관측들 — 새 것이 앞."""
    run = [history[-1]]
    for older in reversed(history[:-1]):
        gap = datetime.fromisoformat(run[-1]["at"]) - datetime.fromisoformat(older["at"])
        if gap.total_seconds() > STALE_S:
            break
        run.append(older)
    return run


def evaluate(history: list[dict]) -> list[Finding]:
    """`history` 는 오래된 것 → 방금 것. 지금 성립하는 사고를 전부 돌려준다."""
    if not history:
        return []
    run = _run(history)
    last = run[0]
    found: list[Finding] = []

    if last["status"] == 503:
        found.append(Finding("health-down", DANGER, "/health 503"))
    elif len(run) >= 2 and not any(o["up"] for o in run[:2]):
        found.append(Finding("health-down", DANGER, f"/health 2회 연속 실패 ({last['error']})"))

    if len(run) >= 3 and all(o["up"] and o["ms"] > SLOW_MS for o in run[:3]):
        found.append(Finding("health-slow", WARN, f"/health 3회 연속 {SLOW_MS // 1000}초 초과 ({last['ms']}ms)"))

    days = last["cert_days"]
    if days is not None and days <= CERT_WARN_DAYS:
        level = DANGER if days <= CERT_CRIT_DAYS else WARN
        found.append(Finding("cert-expiry", level, f"인증서 만료까지 {days}일" if days >= 0 else f"인증서 만료 {-days}일 지남"))

    if len(run) >= 2 and all(o["up"] and o["cert_error"] for o in run[:2]):
        found.append(Finding("cert-check-failed", WARN, f"인증서 확인 2회 연속 실패 ({last['cert_error']})"))
    return found


def holds(last: dict) -> set[str]:
    """방금 관측으로는 「해소됐다」 고 말할 수 없는 사고들 — 이것들은 판정에서 빠져도 닫지 않는다.

    사고를 닫는 것은 증거다: 생존은 성공한 점검, 느림은 빠른 성공, 인증서는 읽어 낸 인증서.
    감시가 한동안 꺼졌다 돌아와 「연속」 을 잇지 못하거나 인증서를 못 읽은 것은 해소가 아니다.
    """
    held: set[str] = set()
    if not last["up"]:
        held |= {"health-down", "health-slow"}
    elif last["ms"] > SLOW_MS:
        held.add("health-slow")
    if last["cert_error"]:
        held |= {"cert-expiry", "cert-check-failed"}
    return held


def sync(open_now: dict[str, dict], findings: list[Finding], at: str,
         hold: set[str] | frozenset[str] = frozenset()) -> tuple[dict[str, dict], list[dict]]:
    """열린 사고와 이번 판정을 맞춘다 — `(새 open, 이벤트)`. 같은 사고는 다시 열지 않는다.

    `hold` 에 든 사고는 이번 판정에 없어도 닫지 않고 그대로 둔다."""
    result: dict[str, dict] = {}
    events: list[dict] = []
    for f in findings:
        old = open_now.get(f.key)
        if old is None:
            result[f.key] = {"key": f.key, "level": f.level, "text": f.text, "opened_at": at, "last_seen": at}
            events.append({"at": at, "type": "opened", "key": f.key, "level": f.level, "text": f.text})
            continue
        result[f.key] = {**old, "level": f.level, "text": f.text, "last_seen": at}
        if old["level"] != f.level:
            events.append({"at": at, "type": "level", "key": f.key, "level": f.level, "text": f.text})
    for key, old in open_now.items():
        if key in result:
            continue
        if key in hold:
            result[key] = {**old, "last_seen": at}
        else:
            events.append({"at": at, "type": "closed", "key": key, "level": old["level"], "text": ""})
    return result, events
