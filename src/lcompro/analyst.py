"""분석 — 건 하나에 대한 읽기 전용 리포트. 엘컴에이전트 자신의 기록과 지식 폴더만 읽는다.

운영계에는 아무것도 보내지 않고, 아무것도 쓰지 않는다. 모르는 것은 `미수집` 으로 적는다.
AI 가 켜져 있으면(`ai`) 모은 근거를 넘겨 해설 한 단을 더 받는다 — 실패하면 실패했다고 적고 규칙 기반 분석은 그대로 단다.
넘기는 것은 이 건의 제목 · 내용과 근거뿐이다. 다른 건의 글(「비슷한 과거 요청」)은 넘기지 않는다.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import flow, reading, summary, views
from .knowledge import Knowledge, KnowledgeError
from .store import Store

WINDOW = timedelta(minutes=60)
SIMILAR_MIN, SIMILAR_MAX = 2, 3
RULE_MODE = "규칙 기반 분석 (AI 미사용)"
SIMILAR = "비슷한 과거 요청"          # 이 단은 화면에만 싣고 AI 모델에는 보내지 않는다 — 다른 건의 글이다
UNSEEN = ("MES 안의 오류 로그 · DB · 배포 버전 · 백업: 미수집 (MES 운영 창구 없음)",
          "서버 안의 컨테이너 · 디스크 · 메모리: 미수집 (서버 접속 권한 없음)")


@dataclass
class Result:
    report: dict                                   # {"mode": 글자, "sections": [{"title", "lines"}]}
    log: list[dict] = field(default_factory=list)  # 실행 기록에 남길 줄 — {action, text, ok, tokens_in, tokens_out, cost_usd}


def _hm(value: str | datetime) -> str:
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return moment.astimezone(summary.KST).strftime("%m-%d %H:%M")


def _tokens(text: str) -> list[str]:
    return [w for w in re.split(r"[^\w]+", text.lower()) if len(w) >= 2]


def _shared(a: list[str], b: list[str]) -> int:
    """조사가 붙은 낱말도 같은 낱말로 센다 — 한쪽이 다른 쪽으로 시작하면 같다."""
    return sum(1 for x in set(a) if any(x.startswith(y) or y.startswith(x) for y in set(b)))


def _state(store: Store, now: datetime) -> list[str]:
    last, open_now = store.last_check(), store.open_incidents()
    lines = [f"지금 상태: {summary.overall(last, open_now, now)}"]
    if last:
        result = f"응답 {last['ms']}ms" if last["up"] else f"실패 ({last['error']})"
        lines.append(f"마지막 점검 {_hm(last['at'])} — {result}")
        lines.append(f"인증서: {views.cert_text(last)}")
    lines += [f"열린 사고 [{i['level']}] {i['key']} — {i['text']} ({_hm(i['opened_at'])}부터)" for i in open_now.values()]
    if not open_now:
        lines.append("열린 사고 없음")
    return lines


def _window(store: Store, ticket: dict) -> list[str]:
    anchor = datetime.fromisoformat(ticket["ref"].rsplit("@", 1)[1] if ticket["ref"] else ticket["created_at"])
    start, end = anchor - WINDOW, anchor + timedelta(seconds=1)
    checks = store.checks_between(start, end)
    head = f"{_hm(start)} ~ {_hm(anchor)} ({'사고가 열리기' if ticket['ref'] else '요청이 들어오기'} 전 60분)"
    if not checks:
        return [head, "미수집 — 이 구간에 점검 기록이 없다 (감시 공백)"]
    failed = [c for c in checks if not c["up"]]
    kinds = " · ".join(f"{k} {n}" for k, n in Counter(c["error"] for c in failed).most_common())
    lines = [head, f"점검 {len(checks)}회 중 실패 {len(failed)}회" + (f" ({kinds})" if failed else "")]
    if failed:
        lines.append(f"첫 실패 {_hm(failed[0]['at'])}")
    ok_ms = [c["ms"] for c in checks if c["up"]]
    if ok_ms:
        lines.append(f"성공한 점검의 가장 느린 응답 {max(ok_ms)}ms")
    return lines


def _runbooks(knowledge: Knowledge, ticket: dict, log: list[dict]) -> list[str]:
    text = f"{ticket['title']}\n{ticket['body']}\n{ticket['ref'] or ''}"
    try:
        hits = knowledge.search(text)
    except KnowledgeError as exc:
        log.append({"action": "런북 찾기", "text": str(exc), "ok": False})
        return [f"미수집 — {exc}"]
    log.append({"action": "런북 찾기", "text": f"{len(hits)}건 — " + (", ".join(h["path"] for h in hits) or "맞는 런북 없음")})
    if not hits:
        return ["맞는 런북 없음 — 이 건을 닫을 때 적은 처리 결과가 다음 분석의 근거가 된다"]
    lines = []
    for hit in hits:
        lines.append(f"{hit['title']} ({hit['path']}) — 맞은 낱말: {', '.join(hit['matched'])}")
        lines += hit["steps"]
    return lines


def _similar(store: Store, ticket: dict, log: list[dict]) -> list[str]:
    mine = _tokens(ticket["title"])
    scored = []
    for past in store.tickets(stages=(flow.DONE,)):
        if past["key"] != ticket["key"]:
            score = _shared(mine, _tokens(past["title"]))
            if score >= SIMILAR_MIN:
                scored.append((score, past))
    scored.sort(key=lambda pair: -pair[0])
    log.append({"action": "과거 요청 찾기", "text": f"{len(scored)}건"})
    if not scored:
        return ["비슷한 과거 요청 없음"]
    return [f"{p['key']} {p['title']} — {p['outcome']}" + (f": {p['note']}" if p["note"] else "")
            for _, p in scored[:SIMILAR_MAX]]


def _duty(ticket: dict) -> list[str]:
    kind = flow.KINDS[ticket["kind"]]
    lines = [f"유형: {kind.name}", f"지금 사람이 할 일: {kind.now_human}",
             f"처리 절차 {len(kind.tasks)}걸음: {' → '.join(t.name for t in kind.tasks)} — 한 것을 이 건에 표시한다",
             f"지금 단계({flow.STEP})에서 에이전트는 분석 리포트만 단다 — 운영 시스템에 쓰지 않는다"]
    if kind.name == flow.ALARM:
        lines.append("에이전트가 한 일: 알람을 받아 장애 건을 만들고 1차 분석했다")
    else:
        lines.append(f"다음 단계에서(아직 안 함) 에이전트: {kind.agent} / 사람: {kind.human}")
    return lines


def analyze(store: Store, ticket: dict, now: datetime, *, knowledge: Knowledge, ai=None) -> Result:
    log: list[dict] = []
    window = _window(store, ticket)
    log.append({"action": "점검 기록 읽기", "text": window[1]})
    sections = [
        {"title": "지금 서비스 상태", "lines": _state(store, now)},
        {"title": "그때의 점검 기록", "lines": window},
        {"title": "관련 런북", "lines": _runbooks(knowledge, ticket, log)},
        {"title": SIMILAR, "lines": _similar(store, ticket, log)},
        {"title": "이 유형에서 사람이 할 일", "lines": _duty(ticket)},
        {"title": "엘컴에이전트가 보지 못한 것", "lines": list(UNSEEN)},
    ]
    if ticket["source"] == flow.REQUEST:                 # 알람의 글은 감시가 만든 것이라 읽을 조건이 없다
        read = reading.read(ticket["kind"], ticket["title"], ticket["body"])
        log.append({"action": "요청 읽기", "text": read[-1]})
        sections.insert(1, {"title": "요청에서 읽은 것", "lines": read})
    mode = RULE_MODE
    if ai is not None:
        from .llm import AiError
        try:
            answer = ai.explain(ticket, [s for s in sections if s["title"] != SIMILAR])
        except AiError as exc:
            mode = "규칙 기반 분석 (AI 분석 실패)"
            log.append({"action": "AI 분석", "text": f"실패 — {exc}", "ok": False})
            sections.append({"title": "AI 분석", "lines": [f"AI 분석 실패 — {exc}. 위는 규칙 기반 분석뿐이다."]})
        else:
            mode = "규칙 기반 분석 + AI 분석"
            log.append({"action": "AI 분석", "text": f"{answer.model} · 입력 {answer.tokens_in} · 출력 {answer.tokens_out} 토큰",
                        "tokens_in": answer.tokens_in, "tokens_out": answer.tokens_out, "cost_usd": answer.cost_usd})
            sections.append({"title": "AI 분석", "lines": [
                f"아래는 AI 모델({answer.model})이 위 근거만 보고 쓴 해설이다 — 사실 확인은 사람이 한다",
                *[line for line in answer.text.splitlines() if line.strip()]]})
    return Result(report={"mode": mode, "sections": sections}, log=log)
