"""요청마다 에이전트 하나 — 접수·분류 → 의도 확인(사람) → 분석 → 사람 처리 → 완료. 한 턴에 한 단계."""
from datetime import datetime, timedelta, timezone

import pytest

from lcompro import agent, flow, rules, triage
from lcompro.knowledge import Knowledge
from lcompro.store import Store, iso

NOW = datetime(2026, 12, 28, 5, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "l.db")


@pytest.fixture
def kb(tmp_path):
    root = tmp_path / "kb"
    (root / "runbooks").mkdir(parents=True)
    (root / "index.md").write_text(
        "# 지식\n\n- [health-down 대응](runbooks/health-down.md) — 낱말: health-down, 접속, 안 열\n", encoding="utf-8")
    (root / "runbooks" / "health-down.md").write_text(
        "# health-down 대응\n\n요약 한 줄.\n\n## 확인 순서\n\n- 첫째를 본다\n- 둘째를 본다\n\n## 엘컴에이전트가 모르는 것\n\n- 서버 접속 방법\n",
        encoding="utf-8")
    return Knowledge(root)


def check(minutes_ago, **kw):
    at = iso(NOW - timedelta(minutes=minutes_ago))
    return {"at": at, "up": True, "status": 200, "ms": 200, "error": "", "cert_days": 70, "cert_error": "", **kw}


def run(store, kb, **kw):
    return agent.run_ready(store, now=lambda: NOW, knowledge=kb, **kw)


def actions(store, key):
    return [(s["actor"], s["action"]) for s in store.steps(key)]


# ── 접수·분류 ──
@pytest.mark.parametrize("title, kind", [
    ("생산일보 저장할 때 오류가 납니다", "오류 처리"),
    ("12월 출하 내역을 엑셀로 뽑아 주세요", "데이터 추출"),
    ("입고 수량을 잘못 입력했습니다 수정해 주세요", "데이터 수정"),
    ("재고 화면에 합계 줄을 추가해 주세요", "기능개선"),
    ("월마감은 어떻게 하나요", "문의 응답"),
])
def test_triage_picks_one_of_the_five_kinds(title, kind):
    assert triage.classify(title, "")[0] == kind


def test_triage_falls_back_to_inquiry_and_says_nothing_matched():
    assert triage.classify("ㅁㄴㅇㄹ", "") == ("문의 응답", [])


# ── 요청: 의도 확인에서 멈추고, 사람이 승인해야 분석한다 ──
def test_request_stops_at_the_intent_gate_and_waits_for_a_person(store, kb):
    t = agent.open_request(store, title="생산일보 저장할 때 오류가 납니다", body="", kind="", requester="operator", now=NOW)
    assert t["key"] == "LP-1" and t["stage"] == flow.RECEIVED
    assert run(store, kb) == 1                                   # 한 턴만 돌고 멈춘다
    t = store.ticket("LP-1")
    assert (t["stage"], t["kind"]) == (flow.INTENT, "오류 처리")
    assert "오류 처리" in t["intent"] and t["report"] == ""       # 승인 전에는 분석하지 않는다
    assert run(store, kb) == 0                                   # 사람 차례에는 깨어나지 않는다
    assert actions(store, "LP-1") == [("사람", "요청 접수"), ("에이전트", "분류"), ("에이전트", "의도 확인 요청")]


def test_requester_chosen_kind_is_kept(store, kb):
    agent.open_request(store, title="월마감은 어떻게 하나요", body="", kind="기능개선", requester="operator", now=NOW)
    run(store, kb)
    assert store.ticket("LP-1")["kind"] == "기능개선"


def test_approval_can_correct_the_kind_and_then_analysis_is_attached(store, kb):
    agent.open_request(store, title="화면이 안 열립니다", body="접속이 안 돼요", kind="", requester="operator", now=NOW)
    run(store, kb)
    agent.decide_intent(store, "LP-1", approve=True, kind="문의 응답", note="", by="operator", now=NOW)
    assert store.ticket("LP-1")["stage"] == flow.ANALYSIS
    assert run(store, kb) == 1
    t = store.ticket("LP-1")
    assert (t["stage"], t["kind"]) == (flow.HUMAN, "문의 응답")
    titles = [s["title"] for s in t["report"]["sections"]]
    assert titles[0] == "지금 서비스 상태" and "엘컴에이전트가 보지 못한 것" in titles
    assert t["report"]["mode"] == "규칙 기반 분석 (AI 미사용)"


def test_rejecting_the_intent_closes_the_request_without_analysis(store, kb):
    agent.open_request(store, title="월마감은 어떻게 하나요", body="", kind="", requester="operator", now=NOW)
    run(store, kb)
    agent.decide_intent(store, "LP-1", approve=False, kind=None, note="전화로 답함", by="operator", now=NOW)
    t = store.ticket("LP-1")
    assert (t["stage"], t["outcome"], t["note"], t["report"]) == (flow.DONE, "반려", "전화로 답함", "")
    assert run(store, kb) == 0


def test_wrong_stage_actions_are_refused(store, kb):
    agent.open_request(store, title="월마감은 어떻게 하나요", body="", kind="", requester="operator", now=NOW)
    with pytest.raises(flow.NotAllowed):                         # 아직 의도 확인 단계가 아니다
        agent.decide_intent(store, "LP-1", approve=True, kind=None, note="", by="operator", now=NOW)
    run(store, kb)
    with pytest.raises(flow.NotAllowed):                         # 분석 전에는 닫을 수 없다(반려는 의도 확인에서)
        agent.close(store, "LP-1", outcome="처리함", note="", by="operator", now=NOW)
    with pytest.raises(flow.NotAllowed):
        agent.decide_intent(store, "LP-1", approve=True, kind="없는 유형", note="", by="operator", now=NOW)


def test_person_closes_with_an_outcome(store, kb):
    agent.open_request(store, title="월마감은 어떻게 하나요", body="", kind="", requester="operator", now=NOW)
    run(store, kb)
    agent.decide_intent(store, "LP-1", approve=True, kind=None, note="", by="operator", now=NOW)
    run(store, kb)
    with pytest.raises(flow.NotAllowed):
        agent.close(store, "LP-1", outcome="모름", note="", by="operator", now=NOW)
    agent.close(store, "LP-1", outcome="처리함", note="매뉴얼 위치를 알려 줌", by="operator", now=NOW)
    t = store.ticket("LP-1")
    assert (t["stage"], t["outcome"], t["closed_at"]) == (flow.DONE, "처리함", iso(NOW))
    assert actions(store, "LP-1")[-1] == ("사람", "닫기")


# ── 알람: 사람을 기다리지 않고 바로 장애 건을 만들고 1차 분석한다 ──
def opened(key="health-down", minutes_ago=0):
    return {"at": iso(NOW - timedelta(minutes=minutes_ago)), "type": "opened", "key": key,
            "level": rules.DANGER, "text": "/health 2회 연속 실패 (timeout)"}


def test_alarm_becomes_a_ticket_and_is_analysed_without_a_gate(store, kb):
    for m, up in ((60, True), (10, False), (5, False)):
        store.add_check(check(m, up=up, status=200 if up else 0, error="" if up else "timeout"))
    assert agent.on_events(store, [opened()]) == ["LP-1"]
    assert run(store, kb) == 2                                   # 분류 턴 + 분석 턴
    t = store.ticket("LP-1")
    assert (t["source"], t["kind"], t["stage"]) == ("알람", flow.ALARM, flow.HUMAN)
    report = {s["title"]: s["lines"] for s in t["report"]["sections"]}
    assert any("점검 3회 중 실패 2회" in line and "timeout 2" in line for line in report["그때의 점검 기록"])
    assert any("health-down 대응" in line for line in report["관련 런북"])
    assert "첫째를 본다" in report["관련 런북"] and "둘째를 본다" in report["관련 런북"]
    assert any("미수집" in line for line in report["엘컴에이전트가 보지 못한 것"])
    assert ("에이전트", "의도 확인 요청") not in actions(store, "LP-1")


def test_same_incident_never_makes_two_tickets_but_a_reopened_one_does(store, kb):
    assert agent.on_events(store, [opened(minutes_ago=30)]) == ["LP-1"]
    assert agent.on_events(store, [opened(minutes_ago=30)]) == []
    assert agent.on_events(store, [opened(minutes_ago=0)]) == ["LP-2"]


def test_incident_closing_is_noted_on_its_ticket_but_a_person_still_closes_it(store, kb):
    agent.on_events(store, [opened(minutes_ago=10)])
    run(store, kb)
    agent.on_events(store, [{"at": iso(NOW), "type": "closed", "key": "health-down", "level": rules.DANGER, "text": ""}])
    assert store.ticket("LP-1")["stage"] == flow.HUMAN
    assert actions(store, "LP-1")[-1] == ("감시", "사고 해소")


def test_alarm_tickets_go_before_requests(store, kb):
    agent.open_request(store, title="월마감은 어떻게 하나요", body="", kind="", requester="operator", now=NOW)
    agent.on_events(store, [opened()])
    assert [t["key"] for t in store.agent_queue()] == ["LP-2", "LP-1"]


# ── 실패는 조용히 넘어가지 않는다 ──
def test_a_failing_turn_is_recorded_and_stops_for_a_person_after_three_tries(store, kb, monkeypatch):
    agent.on_events(store, [opened()])
    run(store, kb, limit=1)                                      # 분류 턴만
    monkeypatch.setattr("lcompro.analyst.analyze", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert run(store, kb) == flow.MAX_ATTEMPTS
    t = store.ticket("LP-1")
    assert (t["stage"], t["resume"], t["attempts"]) == (flow.STUCK, flow.ANALYSIS, flow.MAX_ATTEMPTS)
    failed = [s for s in store.steps("LP-1") if not s["ok"]]
    assert len(failed) == flow.MAX_ATTEMPTS and all("RuntimeError" in s["text"] for s in failed)
    monkeypatch.undo()
    agent.retry(store, "LP-1", by="operator", now=NOW)
    assert store.ticket("LP-1")["stage"] == flow.ANALYSIS and run(store, kb) == 1
    assert store.ticket("LP-1")["stage"] == flow.HUMAN


def test_missing_knowledge_folder_is_said_in_the_report_not_hidden(store, tmp_path):
    agent.on_events(store, [opened()])
    run(store, Knowledge(tmp_path / "nowhere"))
    t = store.ticket("LP-1")
    report = {s["title"]: s["lines"] for s in t["report"]["sections"]}
    assert t["stage"] == flow.HUMAN and any("읽지 못했다" in line for line in report["관련 런북"])
    assert any(not s["ok"] and s["action"] == "런북 찾기" for s in store.steps("LP-1"))


def test_similar_closed_requests_are_cited_with_their_outcome(store, kb):
    for title in ("생산일보 저장 오류", "생산일보 저장할 때 오류가 납니다"):
        agent.open_request(store, title=title, body="", kind="", requester="operator", now=NOW)
    run(store, kb)
    agent.decide_intent(store, "LP-1", approve=True, kind=None, note="", by="operator", now=NOW)
    run(store, kb)
    agent.close(store, "LP-1", outcome="처리함", note="브라우저 캐시를 지우니 됐다", by="operator", now=NOW)
    agent.decide_intent(store, "LP-2", approve=True, kind=None, note="", by="operator", now=NOW)
    run(store, kb)
    lines = {s["title"]: s["lines"] for s in store.ticket("LP-2")["report"]["sections"]}["비슷한 과거 요청"]
    assert any("LP-1" in line and "처리함" in line and "브라우저 캐시를 지우니 됐다" in line for line in lines)


# ── 일꾼 스레드: 깨우면 한 바퀴 돌고 다시 잔다 ──
def test_worker_wakes_on_kick_and_survives_stop(store, kb):
    worker = agent.Worker(store, knowledge=kb)
    worker.start()
    agent.on_events(store, [opened()])
    worker.kick()
    for _ in range(100):
        if store.ticket("LP-1")["stage"] == flow.HUMAN:
            break
        import time; time.sleep(0.02)
    worker.stop()
    assert store.ticket("LP-1")["stage"] == flow.HUMAN and not worker.alive()


def test_usage_counts_agent_turns(store, kb):
    agent.on_events(store, [opened()])
    run(store, kb)
    usage = store.usage_since(NOW - timedelta(days=1))
    assert usage["turns"] == 2 and usage["tokens_in"] == 0 and usage["cost_usd"] is None
