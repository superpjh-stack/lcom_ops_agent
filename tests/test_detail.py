"""상세화 — 감시 항목이 화면에 낱낱이 보이고, 유형마다 처리 절차가 있고, 사람이 한 절차가 기록에 남는다."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from lcompro import agent, flow, reading, rules, summary, views
from lcompro.knowledge import Knowledge
from lcompro.store import Store, iso
from lcompro.web import create_app
from tests.test_auth import PASSWORD, make_cfg

NOW = datetime(2026, 12, 29, 10, 0, tzinfo=summary.KST)


@pytest.fixture
def app_at(tmp_path):
    app = create_app(make_cfg(tmp_path))
    app.state.clock = lambda: NOW
    client = TestClient(app, follow_redirects=False)
    assert client.post("/login", data={"username": "operator", "password": PASSWORD}).status_code == 303
    return client, app.state.store


def check(store, minutes_ago, **kw):
    store.add_check({"at": iso(NOW - timedelta(minutes=minutes_ago)), "up": True, "status": 200, "ms": 200, "error": "",
                     "cert_days": 70, "cert_error": "", **kw})


def open_incident(store, key="health-down", level=rules.DANGER, text="/health 2회 연속 실패 (timeout)", minutes_ago=5):
    at = iso(NOW - timedelta(minutes=minutes_ago))
    event = {"at": at, "type": "opened", "key": key, "level": level, "text": text}
    store.apply({key: {"key": key, "level": level, "text": text, "opened_at": at, "last_seen": at}}, [event])
    return agent.on_events(store, [event])


def to_human(client, store, title="생산일보 저장할 때 오류가 납니다", kind=""):
    """요청 하나를 「사람 처리」 까지 보낸다."""
    key = client.post("/requests", data={"title": title, "kind": kind}).headers["location"].rsplit("/", 1)[1]
    client.post(f"/requests/{key}/intent", data={"decision": "approve", "kind": ""})
    assert store.ticket(key)["stage"] == flow.HUMAN
    return key


# ── 감시 항목 ──
def test_the_catalog_names_every_rule_with_its_threshold_and_runbook():
    by_key = {w.key: w for w in rules.CATALOG}
    assert list(by_key) == ["health-down", "health-slow", "cert-expiry", "cert-check-failed", "watch-gap"]
    assert f"{rules.SLOW_MS // 1000}초" in by_key["health-slow"].basis
    assert f"{rules.CERT_WARN_DAYS}일" in by_key["cert-expiry"].basis and f"{rules.CERT_CRIT_DAYS}일" in by_key["cert-expiry"].basis
    assert f"{rules.STALE_S // 60}분" in by_key["watch-gap"].basis
    docs = {d["path"] for d in Knowledge().docs()}
    assert all(w.runbook in docs for w in rules.CATALOG)             # 항목마다 런북이 실제로 있다


def test_status_page_lists_each_watch_with_its_value_and_state(app_at):
    client, store = app_at
    for minutes in (15, 10, 5):
        check(store, minutes, ms=180 + minutes)
    rows = {w["key"]: w for w in views.status_view(store, NOW)["watches"]}
    assert rows["health-down"]["state"] == "정상" and "응답 185ms" in rows["health-down"]["value"]
    assert "최근 1시간 최대 195ms" in rows["health-slow"]["value"]
    assert rows["cert-expiry"]["value"] == "70일 남음" and rows["cert-check-failed"]["value"] == "확인됨"
    assert rows["watch-gap"]["value"] == "마지막 점검 5분 전" and rows["watch-gap"]["state"] == "정상"
    html = client.get("/").text
    assert "감시 항목" in html and all(w.name in html and w.basis in html for w in rules.CATALOG)
    assert "5분마다" in html


def test_an_open_incident_shows_on_its_watch_row_with_the_ticket(app_at):
    client, store = app_at
    check(store, 10, up=False, status=0, ms=0, error="timeout")
    check(store, 5, up=False, status=0, ms=0, error="timeout")
    assert open_incident(store) == ["LP-1"]
    row = {w["key"]: w for w in views.status_view(store, NOW)["watches"]}["health-down"]
    assert (row["state"], row["ticket"]) == ("위험", "LP-1") and "실패 (timeout)" in row["value"] and "연속 2회" in row["value"]
    html = client.get("/").text
    assert 'href="/requests/LP-1"' in html
    assert 'href="/requests/LP-1"' in client.get("/incidents").text    # 사고 목록에서도 건으로 간다


def test_without_checks_every_watch_is_uncollected_and_stale_checks_are_a_gap(tmp_path):
    store = Store(tmp_path / "l.db")
    assert {w["state"] for w in views.status_view(store, NOW)["watches"]} == {"미수집"}
    check(store, 60)
    rows = {w["key"]: w for w in views.status_view(store, NOW)["watches"]}
    assert rows["watch-gap"]["state"] == "감시 공백" and rows["watch-gap"]["value"] == "마지막 점검 1시간 0분 전"
    assert rows["health-down"]["state"] == "감시 공백"                  # 오래된 값으로 「정상」 이라 하지 않는다


def test_a_watch_that_cannot_be_judged_right_now_is_not_called_normal(tmp_path):
    store = Store(tmp_path / "l.db")
    check(store, 10)
    check(store, 5, up=False, status=0, ms=0, error="timeout")          # 실패 1회 — 아직 사고는 아니다
    rows = {w["key"]: w for w in views.status_view(store, NOW)["watches"]}
    assert rows["health-down"]["state"] == "판정 보류" and "연속 1회" in rows["health-down"]["value"]
    assert rows["health-slow"]["state"] == "판정 보류"                    # 답이 없으니 느린지 잴 수 없다
    assert rows["cert-expiry"]["state"] == "정상"


# ── 유형별 처리 절차 ──
def test_every_kind_has_a_procedure_with_unique_keys():
    for kind in flow.KINDS.values():
        keys = [t.key for t in kind.tasks]
        assert len(keys) >= 3 and len(set(keys)) == len(keys), kind.name
        assert all(t.name and t.detail for t in kind.tasks)
    assert [t.name for t in flow.KINDS["오류 처리"].tasks] == ["재현", "원인 찾기", "고치기 · 테스트", "검토", "배포", "완료 보고"]
    assert [t.name for t in flow.KINDS["데이터 추출"].tasks] == ["조건 확정", "데이터 뽑기", "결과 검토", "요청자에게 전달"]
    assert [t.name for t in flow.KINDS[flow.ALARM].tasks] == ["원인 살피기", "조치", "해소 확인", "장애 정리"]


def test_the_procedure_is_offered_at_the_human_stage_and_a_done_step_is_recorded(app_at):
    client, store = app_at
    key = to_human(client, store)
    html = client.get(f"/requests/{key}").text
    assert "처리 절차" in html and all(t.name in html for t in flow.KINDS["오류 처리"].tasks)
    assert html.count(f'action="/requests/{key}/tasks"') == 6
    r = client.post(f"/requests/{key}/tasks", data={"task": "reproduce", "state": "함", "note": "같은 순서로 다시 났다"})
    assert r.status_code == 303 and r.headers["location"] == f"/requests/{key}"
    assert store.tasks_of(key)["reproduce"]["state"] == "함"
    step = store.steps(key)[-1]
    assert (step["actor"], step["action"]) == ("사람", "절차 확인") and "재현 — 함: 같은 순서로 다시 났다" in step["text"]
    html = client.get(f"/requests/{key}").text
    assert html.count(f'action="/requests/{key}/tasks"') == 5 and "같은 순서로 다시 났다" in html
    assert "남은 절차 5개" in html


@pytest.mark.parametrize("data, status, word", [
    ({"task": "reproduce", "state": "건너뜀", "note": ""}, 422, "사유"),
    ({"task": "reproduce", "state": "언젠가"}, 422, "함 또는 건너뜀"),
    ({"task": "reproduce", "state": "함", "note": "가" * 501}, 422, "500자"),
    ({"task": "없는-절차", "state": "함"}, 409, "없는 절차"),
])
def test_a_bad_procedure_post_is_refused_with_a_sentence(app_at, data, status, word):
    client, store = app_at
    key = to_human(client, store)
    r = client.post(f"/requests/{key}/tasks", data=data)
    assert r.status_code == status and word in r.text and store.tasks_of(key) == {}


def test_a_step_can_only_be_checked_while_a_person_is_handling_it(app_at):
    client, store = app_at
    key = client.post("/requests", data={"title": "생산일보 저장할 때 오류가 납니다"}).headers["location"].rsplit("/", 1)[1]
    r = client.post(f"/requests/{key}/tasks", data={"task": "reproduce", "state": "함"})       # 아직 의도 확인
    assert r.status_code == 409 and "「의도 확인」 단계라" in r.text
    assert client.post("/requests/LP-9/tasks", data={"task": "reproduce", "state": "함"}).status_code == 404
    fresh = TestClient(client.app, follow_redirects=False)
    assert fresh.post(f"/requests/{key}/tasks", data={"task": "reproduce", "state": "함"}).headers["location"] == "/login"


def test_closing_with_steps_left_says_which_were_not_confirmed(app_at):
    client, store = app_at
    key = to_human(client, store, title="12월 출하 내역을 엑셀로 뽑아 주세요")              # 데이터 추출 — 절차 4개
    client.post(f"/requests/{key}/tasks", data={"task": "scope", "state": "함"})
    client.post(f"/requests/{key}/tasks", data={"task": "review", "state": "건너뜀", "note": "건수가 적어 생략"})
    assert "닫으면 「확인 안 함」 으로 남는다" in client.get(f"/requests/{key}").text
    client.post(f"/requests/{key}/close", data={"outcome": "처리함", "note": "엑셀로 전달"})
    closing = [s for s in store.steps(key) if s["action"] == "닫기"][-1]["text"]
    assert "절차 4개 중 2개 확인 안 함 (데이터 뽑기, 요청자에게 전달)" in closing
    html = client.get(f"/requests/{key}").text
    assert "확인 안 함" in html and "건수가 적어 생략" in html and f'action="/requests/{key}/tasks"' not in html


def test_closing_as_rejected_or_duplicate_does_not_complain_about_steps(app_at):
    client, store = app_at
    key = to_human(client, store)
    client.post(f"/requests/{key}/close", data={"outcome": "중복", "note": ""})
    assert "확인 안 함" not in [s for s in store.steps(key) if s["action"] == "닫기"][-1]["text"]


def test_when_the_watch_closes_the_incident_it_fills_the_recovery_step(tmp_path):
    store = Store(tmp_path / "l.db")
    open_incident(store)
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge())
    agent.on_events(store, [{"at": iso(NOW), "type": "closed", "key": "health-down", "level": rules.DANGER, "text": ""}])
    done = store.tasks_of("LP-1")["recover"]
    assert (done["state"], done["by"]) == ("함", "감시") and store.ticket("LP-1")["stage"] == flow.HUMAN


# ── 요청에서 읽은 것 ──
@pytest.mark.parametrize("kind, title, body, found, missing", [
    ("데이터 추출", "12월 출하 내역을 엑셀로 뽑아 주세요", "", ["대상 업무: 출하", "기간: 12월", "받을 형식: 엑셀"], []),
    ("데이터 추출", "출하 내역 좀 뽑아 주세요", "", ["대상 업무: 출하"], ["기간", "받을 형식"]),
    ("오류 처리", "생산일보 저장할 때 오류가 납니다", "오늘 오전 9시쯤 「저장하지 못했습니다」 라고 뜹니다",
     ["대상 업무: 생산일보", "언제: 오늘, 오전, 9시", "보인 것: 저장하지 못했습니다"], []),
    ("오류 처리", "화면이 이상해요", "", [], ["대상 업무", "언제", "보인 것"]),
    ("데이터 수정", "LOT 번호 A-20261 의 수량을 100에서 120으로 정정해 주세요", "",
     ["대상 업무: LOT", "대상 번호: A-20261", "바꿀 내용: 100에서 120으로"], []),
    ("기능개선", "검사일보에 사진을 넣을 수 있으면 좋겠습니다", "불량을 설명하기 위해 필요합니다", ["대상 업무: 검사일보", "이유: 위해, 필요"], []),
    ("문의 응답", "월마감은 어떻게 하나요", "", [], ["대상 업무"]),
])
def test_reading_finds_what_the_request_says_and_what_it_leaves_out(kind, title, body, found, missing):
    lines = reading.read(kind, title, body)
    assert "낱말 규칙" in lines[0]
    for line in found:
        assert line in lines, (line, lines)
    last = lines[-1]
    if missing:
        assert last == "요청에 없는 것 — 요청자에게 묻는다: " + ", ".join(missing)
    else:
        assert last == "이 유형에 필요한 것이 다 적혀 있다"


def test_the_report_carries_what_was_read_for_requests_but_not_for_alarms(app_at):
    client, store = app_at
    key = to_human(client, store, title="출하 내역 좀 뽑아 주세요")
    sections = {s["title"]: s["lines"] for s in store.ticket(key)["report"]["sections"]}
    assert sections["요청에서 읽은 것"][-1] == "요청에 없는 것 — 요청자에게 묻는다: 기간, 받을 형식"
    assert any(s["action"] == "요청 읽기" for s in store.steps(key))
    open_incident(store)
    agent.run_ready(store, now=lambda: NOW, knowledge=client.app.state.knowledge)
    assert "요청에서 읽은 것" not in {s["title"] for s in store.ticket("LP-2")["report"]["sections"]}


# ── 관제: 유형별 흐름 · 기준선 ──
def test_control_shows_a_lane_per_kind_with_the_ticket_at_its_next_step(app_at):
    client, store = app_at
    a = to_human(client, store)                                                         # 오류 처리 — 첫 절차 「재현」
    client.post(f"/requests/{a}/tasks", data={"task": "reproduce", "state": "함"})       # → 「원인 찾기」
    b = client.post("/requests", data={"title": "출하 내역 좀 뽑아 주세요"}).headers["location"].rsplit("/", 1)[1]   # 의도 확인
    lanes = {lane["kind"]: lane for lane in views.control_view(store, NOW, ai_on=False, ai_model="m")["lanes"]}
    assert list(lanes) == list(flow.KINDS)
    names = [n["name"] for n in lanes["오류 처리"]["nodes"]]
    assert names == ["접수 · 분류", "의도 확인", "분석", "재현", "원인 찾기", "고치기 · 테스트", "검토", "배포", "완료 보고", "닫기", "완료"]
    at = {n["name"]: n["tickets"] for n in lanes["오류 처리"]["nodes"]}
    assert at["원인 찾기"] == [a] and at["재현"] == []
    assert {n["name"]: n["tickets"] for n in lanes["데이터 추출"]["nodes"]}["의도 확인"] == [b]
    assert "의도 확인" not in [n["name"] for n in lanes[flow.ALARM]["nodes"]]              # 알람은 의도 확인이 없다
    html = client.get("/control").text
    assert "유형별 흐름" in html and "원인 찾기" in html and "당번 호출" in html and "알림 미정" in html


def test_a_ticket_with_every_step_done_waits_at_closing(app_at):
    client, store = app_at
    key = to_human(client, store, title="월마감은 어떻게 하나요")                          # 문의 응답
    for task in flow.KINDS["문의 응답"].tasks:
        if not task.optional:
            client.post(f"/requests/{key}/tasks", data={"task": task.key, "state": "함"})
    lane = next(l for l in views.control_view(store, NOW, ai_on=False, ai_model="m")["lanes"] if l["kind"] == "문의 응답")
    assert {n["name"]: n["tickets"] for n in lane["nodes"]}["닫기"] == [key]
    assert "절차를 다 확인했다" in client.get(f"/requests/{key}").text


def test_control_shows_a_thirty_day_baseline_per_kind(app_at):
    client, store = app_at
    key = to_human(client, store)
    client.post(f"/requests/{key}/close", data={"outcome": "처리함", "note": ""})
    to_human(client, store)
    rows = {r["kind"]: r for r in views.control_view(store, NOW, ai_on=False, ai_model="m")["baseline"]}
    assert (rows["오류 처리"]["received"], rows["오류 처리"]["closed"], rows["오류 처리"]["open"]) == (2, 1, 1)
    assert rows["오류 처리"]["took"] == "0분" and rows["오류 처리"]["outcomes"] == "처리함 1"
    assert rows["기능개선"]["received"] == 0 and rows["기능개선"]["took"] == "미수집"
    html = client.get("/control").text
    assert "기준선" in html and "최근 30일" in html


def test_hour_strip_distinguishes_mixed_results_from_missing_hours(app_at):
    client, store = app_at
    check(store, 10)
    check(store, 5, up=False, status=0, ms=0, error="timeout")
    html = client.get("/").text
    assert 'class="fail" role="img" aria-label="9시 · 점검 2회 · 실패 1회"' in html
    assert html.count('class="miss"') == 23
