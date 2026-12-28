"""관제 · 요청 화면 — 사람이 결정할 곳만 화면에 뜨고, 나머지는 에이전트가 돈 기록으로 남는다."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from lcompro import agent, flow, rules, summary, watch
from lcompro.store import iso
from lcompro.web import create_app
from tests.fixtures import server  # noqa: F401
from tests.test_auth import PASSWORD, make_cfg

NOW = datetime(2026, 12, 28, 14, 7, tzinfo=summary.KST)


@pytest.fixture
def app_at(tmp_path):
    app = create_app(make_cfg(tmp_path))
    app.state.clock = lambda: NOW
    client = TestClient(app, follow_redirects=False)
    assert client.post("/login", data={"username": "operator", "password": PASSWORD}).status_code == 303
    return client, app.state.store


def new_request(client, title="생산일보 저장할 때 오류가 납니다", body="", kind=""):
    return client.post("/requests", data={"title": title, "body": body, "kind": kind})


def alarm(store, key="health-down"):
    return agent.on_events(store, [{"at": iso(NOW), "type": "opened", "key": key, "level": rules.DANGER,
                                    "text": "/health 2회 연속 실패 (timeout)"}])


@pytest.mark.parametrize("path", ["/control", "/requests", "/requests/LP-1"])
def test_pages_need_login(tmp_path, path):
    client = TestClient(create_app(make_cfg(tmp_path)), follow_redirects=False)
    r = client.get(path)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.post("/requests", data={"title": "x"}).headers["location"] == "/login"     # 성공도 303 이라 주소로 가린다
    assert client.post("/requests/LP-1/close", data={"outcome": "처리함"}).headers["location"] == "/login"
    assert client.app.state.store.tickets() == []


def test_menu_has_control_and_requests(app_at):
    client, _ = app_at
    html = client.get("/control").text
    nav = html.split('<nav aria-label="주 메뉴">')[1].split("</nav>")[0]
    assert '<a href="/control" aria-current="page">' in nav and "<span>관제</span>" in nav
    assert '<a href="/requests">' in nav and "<span>요청</span>" in nav and nav.count('aria-current="page"') == 1


def test_request_form_offers_auto_and_the_five_kinds_and_says_ai_is_off(app_at):
    client, _ = app_at
    html = client.get("/requests").text
    assert '<option value="">자동 분류</option>' in html
    assert all(f'<option value="{k}">{k}</option>' in html for k in flow.REQUEST_KINDS) and "장애</option>" not in html
    assert "AI 분석 꺼짐" in html and "아직 들어온 요청이 없다" in html


def test_new_request_runs_one_turn_and_stops_at_the_intent_gate(app_at):
    client, store = app_at
    r = new_request(client)
    assert r.status_code == 303 and r.headers["location"] == "/requests/LP-1"
    html = client.get("/requests/LP-1").text
    assert store.ticket("LP-1")["stage"] == flow.INTENT
    assert "사람의 결정을 기다린다" in html and "유형을 「오류 처리」" in html
    assert 'action="/requests/LP-1/intent"' in html and 'value="approve"' in html and 'value="reject"' in html
    assert "분석 리포트" not in html.split("실행 기록")[0]            # 승인 전에는 리포트가 없다
    assert 'http-equiv="refresh"' not in html                        # 사람 차례에는 새로 고치지 않는다


@pytest.mark.parametrize("data, word", [
    ({"title": "", "body": ""}, "제목"),
    ({"title": "가" * 121}, "120자"),
    ({"title": "제목", "body": "가" * 4001}, "4000자"),
    ({"title": "제목", "kind": "장애"}, "유형"),
])
def test_bad_input_is_422_with_a_sentence_and_nothing_is_saved(app_at, data, word):
    client, store = app_at
    r = client.post("/requests", data=data)
    assert r.status_code == 422 and word in r.text and store.tickets() == []


def test_approving_with_a_corrected_kind_attaches_the_report_and_the_log(app_at):
    client, store = app_at
    new_request(client)
    r = client.post("/requests/LP-1/intent", data={"decision": "approve", "kind": "문의 응답"})
    assert r.status_code == 303 and r.headers["location"] == "/requests/LP-1"
    html = client.get("/requests/LP-1").text
    assert store.ticket("LP-1")["stage"] == flow.HUMAN
    for text in ("규칙 기반 분석 (AI 미사용)", "지금 서비스 상태", "그때의 점검 기록", "엘컴에이전트가 보지 못한 것",
                 "유형을 「오류 처리」 에서 「문의 응답」 (으)로 고침", "분석 리포트 첨부", 'action="/requests/LP-1/close"'):
        assert text in html, text
    assert 'action="/requests/LP-1/intent"' not in html


def test_closing_records_the_outcome_and_removes_the_forms(app_at):
    client, store = app_at
    new_request(client)
    client.post("/requests/LP-1/intent", data={"decision": "approve", "kind": ""})
    r = client.post("/requests/LP-1/close", data={"outcome": "처리함", "note": "캐시를 지우니 됐다"})
    assert r.status_code == 303
    html = client.get("/requests/LP-1").text
    assert store.ticket("LP-1")["outcome"] == "처리함" and "처리함 — 캐시를 지우니 됐다" in html
    assert "<form method=\"post\" action=\"/requests/" not in html


def test_rejecting_at_the_gate_closes_it(app_at):
    client, store = app_at
    new_request(client)
    assert client.post("/requests/LP-1/intent", data={"decision": "reject", "note": "전화로 답함"}).status_code == 303
    assert (store.ticket("LP-1")["stage"], store.ticket("LP-1")["outcome"]) == (flow.DONE, "반려")


def test_wrong_stage_or_bad_choice_is_409_and_unknown_key_is_404(app_at):
    client, _ = app_at
    new_request(client)
    r = client.post("/requests/LP-1/close", data={"outcome": "처리함"})
    assert r.status_code == 409 and "「의도 확인」 단계라 닫을 수 없다" in r.text
    assert client.post("/requests/LP-1/intent", data={"decision": "maybe"}).status_code == 409
    assert client.get("/requests/LP-9").status_code == 404
    assert client.post("/requests/LP-9/close", data={"outcome": "처리함"}).status_code == 404


def test_request_text_is_escaped_and_pages_carry_no_script(app_at):
    client, _ = app_at
    new_request(client, title="<script>alert(1)</script> 오류")
    for path in ("/control", "/requests", "/requests/LP-1"):
        html = client.get(path).text
        assert "<script" not in html and "&lt;script&gt;alert(1)" in html, path


# ── 관제 ──
def test_control_says_nothing_waits_when_empty(app_at):
    client, _ = app_at
    html = client.get("/control").text
    assert "기다리는 결정이 없습니다" in html and "STEP 1 · 읽기 전용 분석" in html and "AI 분석 꺼짐" in html
    assert all(k in html for k in flow.KINDS)                       # 유형별 자동화 수준 표


def test_control_counts_what_waits_for_a_person_and_shows_the_board(app_at):
    client, store = app_at
    new_request(client)                                             # → 의도 확인
    alarm(store)
    agent.run_ready(store, now=lambda: NOW, knowledge=client.app.state.knowledge)   # 알람 → 사람 처리
    html = client.get("/control").text
    assert "사람의 결정을 기다리는 일이 2건 있어요" in html
    assert 'href="/requests/LP-1"' in html and 'href="/requests/LP-2"' in html
    assert "의도 확인 — 승인 · 유형 고치기 · 반려" in html and "분석을 보고 처리한 뒤 닫기" in html
    assert html.index('id="col-의도 확인"') < html.index('data-key="LP-1"') < html.index('id="col-분석"')
    assert html.index('id="col-사람 처리"') < html.index('data-key="LP-2"') < html.index('id="col-완료"')
    assert "알람</span>" in html and "오늘 에이전트 턴</dt><dd>3</dd>" in html


def test_control_refreshes_itself_only_while_an_agent_turn_is_pending(app_at):
    client, store = app_at
    alarm(store)                                                    # 접수 — 아직 에이전트가 돌지 않았다
    assert '<meta http-equiv="refresh" content="5">' in client.get("/control").text
    assert '<meta http-equiv="refresh" content="5">' in client.get("/requests/LP-1").text
    agent.run_ready(store, now=lambda: NOW, knowledge=client.app.state.knowledge)
    assert 'http-equiv="refresh"' not in client.get("/control").text


def test_a_stuck_ticket_is_shown_and_can_be_retried(app_at, monkeypatch):
    client, store = app_at
    alarm(store)
    monkeypatch.setattr("lcompro.analyst.analyze", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    agent.run_ready(store, now=lambda: NOW, knowledge=client.app.state.knowledge)
    html = client.get("/control").text
    assert "사람의 결정을 기다리는 일이 1건 있어요" in html and "에이전트가 멈췄다" in html
    detail = client.get("/requests/LP-1").text
    assert "턴 실패" in detail and 'action="/requests/LP-1/retry"' in detail
    monkeypatch.undo()
    assert client.post("/requests/LP-1/retry").status_code == 303
    assert store.ticket("LP-1")["stage"] == flow.HUMAN


def test_status_page_links_the_waiting_count_to_control(app_at):
    client, store = app_at
    new_request(client)
    html = client.get("/").text
    assert "결정 대기" in html and 'href="/control"' in html and "1건" in html


# ── 감시의 알람이 건이 된다 ──
def test_an_outage_seen_by_the_watch_opens_a_ticket(server, tmp_path):  # noqa: F811
    from lcompro.store import Store
    store, got = Store(tmp_path / "l.db"), []
    server.mode = "down"                                            # 503 — 바로 「위험」 사고
    w = watch.Watcher(server.base, store, on_events=lambda events: got.extend(agent.on_events(store, events)))
    w.once()
    assert got == ["LP-1"] and store.ticket("LP-1")["kind"] == flow.ALARM
    w.once()                                                        # 같은 5분 칸 — 다시 만들지 않는다
    assert len(store.tickets()) == 1


def test_stepper_marks_passed_stages_done_and_the_skipped_gate_for_alarms(app_at):
    client, store = app_at
    alarm(store)
    agent.run_ready(store, now=lambda: NOW, knowledge=client.app.state.knowledge)
    html = client.get("/requests/LP-1").text
    assert html.count('class="flow-done') == 2 and 'class="flow-skip' in html and "건너뜀" in html   # 접수 · 분석 / 의도 확인
    new_request(client)
    client.post("/requests/LP-2/intent", data={"decision": "approve", "kind": ""})
    html = client.get("/requests/LP-2").text
    assert html.count('class="flow-done') == 3 and 'class="flow-skip' not in html


def test_what_the_person_does_now_fits_step_one_not_a_later_step(app_at):
    client, store = app_at
    new_request(client)                                              # 오류 처리
    intent = store.ticket("LP-1")["intent"]
    assert "재현하고 원인을 찾아 고친다" in intent and "변경 요청을 검토" not in intent
    client.post("/requests/LP-1/intent", data={"decision": "approve", "kind": ""})
    duty = {s["title"]: s["lines"] for s in store.ticket("LP-1")["report"]["sections"]}["이 유형에서 사람이 할 일"]
    assert any(line.startswith("지금 사람이 할 일: 재현하고 원인을 찾아 고친다") for line in duty)
    assert any("다음 단계" in line and "아직 안 함" in line for line in duty)
    alarm(store)
    agent.run_ready(store, now=lambda: NOW, knowledge=client.app.state.knowledge)
    duty = {s["title"]: s["lines"] for s in store.ticket("LP-2")["report"]["sections"]}["이 유형에서 사람이 할 일"]
    assert not any("아직 안 함" in line for line in duty)             # 장애 건은 에이전트가 이미 할 일을 했다


def test_mobile_navigation_and_install_assets(app_at):
    client, _ = app_at
    html = client.get("/requests").text
    assert 'href="#new"' in html and 'id="new"' in html and 'id="inbox"' in html
    assert 'href="/static/app.webmanifest"' in html and "viewport-fit=cover" in html
    manifest = client.get("/static/app.webmanifest").json()
    assert manifest["start_url"] == "/" and manifest["display"] == "standalone"
    for icon in manifest["icons"]:
        data = client.get("/static/" + icon["src"]).content
        assert data.startswith(b"\x89PNG") and int.from_bytes(data[16:20], "big") == int(icon["sizes"].split("x")[0])
    error = client.post("/requests", data={"title": ""})
    assert error.status_code == 422 and 'class="card compose has-error"' in error.text
