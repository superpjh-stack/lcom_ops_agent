"""검토에서 나온 것 — 건이 사라지지 않는다 · 켰는데 못 쓰면 뜨지 않는다 · 화면의 말이 사실과 같다."""
import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from lcompro import agent, flow, llm, rules, settings, summary, views, watch
from lcompro.knowledge import Knowledge
from lcompro.store import Store, iso
from lcompro.web import create_app
from tests.fixtures import ai_message, server  # noqa: F401
from tests.test_auth import PASSWORD, make_cfg

NOW = datetime(2026, 12, 28, 14, 7, tzinfo=summary.KST)
SECRET = "sk-test-not-a-real-key"
CREDENTIAL_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_IDENTITY_TOKEN",
                  "ANTHROPIC_IDENTITY_TOKEN_FILE", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID",
                  "ANTHROPIC_CONFIG_DIR", "XDG_CONFIG_HOME")


@pytest.fixture
def no_credentials(monkeypatch, tmp_path):
    for name in CREDENTIAL_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))                # 이 PC 의 로그인 프로필도 읽지 않게


def login(app):
    app.state.clock = lambda: NOW
    client = TestClient(app, follow_redirects=False)
    assert client.post("/login", data={"username": "operator", "password": PASSWORD}).status_code == 303
    return client


@pytest.fixture
def app_at(tmp_path):
    app = create_app(make_cfg(tmp_path))
    return login(app), app.state.store


def opened(key="health-down", at=NOW):
    return {"at": iso(at), "type": "opened", "key": key, "level": rules.DANGER, "text": "/health 2회 연속 실패 (timeout)"}


def wait_for(done, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.05)
    return done()


# ── AI 를 켰는데 자격증명이 없다 ──
def test_ai_without_a_credential_is_refused_when_made(no_credentials):
    with pytest.raises(llm.AiError) as exc:
        llm.Ai(model="claude-opus-5-6")
    assert "자격증명" in str(exc.value)


def test_an_empty_key_counts_as_no_credential(no_credentials, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")              # compose 가 빈 값으로 넘기는 경우
    with pytest.raises(llm.AiError) as exc:
        llm.Ai(model="claude-opus-5-6")
    assert "자격증명" in str(exc.value)


def test_a_broken_login_profile_is_named_as_a_credential_problem(no_credentials, monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-profile"))
    with pytest.raises(llm.AiError) as exc:
        llm.Ai(model="claude-opus-5-6")
    assert "자격증명" in str(exc.value)


def test_the_app_does_not_start_with_ai_on_and_no_credential(no_credentials, tmp_path):
    with pytest.raises(settings.SettingsError) as exc:
        create_app(make_cfg(tmp_path, ai=True))
    assert "LCOMPRO_AI" in str(exc.value) and "자격증명" in str(exc.value)


def test_any_failure_inside_the_call_is_an_ai_error_so_the_report_survives(server, tmp_path, monkeypatch):  # noqa: F811
    ai = llm.Ai(model="claude-opus-5-6", api_key=SECRET, base_url=server.base, max_retries=0)

    def boom(**kwargs):
        raise TypeError("Could not resolve authentication method")        # SDK 가 자격증명 없이 불렸을 때 내는 것

    monkeypatch.setattr(ai._client.beta.messages, "create", boom)
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened()])
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge(), ai=ai)
    t = store.ticket("LP-1")
    assert t["stage"] == flow.HUMAN and t["report"]["mode"] == "규칙 기반 분석 (AI 분석 실패)"
    assert "TypeError" in {s["title"]: s["lines"] for s in t["report"]["sections"]}["AI 분석"][0]


# ── 알람은 사라지지 않는다 ──
def test_an_open_incident_without_a_ticket_gets_one_and_only_one(server, tmp_path):  # noqa: F811
    store = Store(tmp_path / "l.db")
    server.mode = "down"
    watch.run_check(server.base, store)                      # 사고는 열렸는데 건을 만들기 전에 프로그램이 죽었다
    assert len(store.open_incidents()) == 1 and store.tickets() == []
    assert agent.reconcile(store) == ["LP-1"]
    t = store.ticket("LP-1")
    assert (t["kind"], t["source"], t["stage"]) == (flow.ALARM, flow.ALARM_SOURCE, flow.RECEIVED)
    assert "health-down" in t["title"] and any(s["action"] == "알람 접수" for s in store.steps("LP-1"))
    assert agent.reconcile(store) == [] and len(store.tickets()) == 1


def test_reconcile_does_not_double_a_ticket_made_from_the_event(server, tmp_path):  # noqa: F811
    store = Store(tmp_path / "l.db")
    server.mode = "down"
    _, events = watch.run_check(server.base, store)
    assert agent.on_events(store, events) == ["LP-1"]
    assert agent.reconcile(store) == [] and len(store.tickets()) == 1


def test_the_watcher_calls_its_hook_every_cycle_even_without_events(server, tmp_path):  # noqa: F811
    calls = []
    w = watch.Watcher(server.base, Store(tmp_path / "l.db"), on_events=calls.append)
    w.once()
    assert calls == [[]]                                     # 이벤트가 없어도 부른다 — 놓친 사고를 그때 메운다


def test_started_app_turns_an_outage_into_an_analysed_ticket(server, tmp_path):  # noqa: F811
    server.mode = "down"
    app = create_app(make_cfg(tmp_path, watch=True, target_base=server.base))
    with TestClient(app):
        store = app.state.store
        assert wait_for(lambda: (store.ticket("LP-1") or {}).get("stage") == flow.HUMAN)
        assert store.ticket("LP-1")["report"]["mode"] == "규칙 기반 분석 (AI 미사용)"
    assert app.state.worker is None


def test_started_app_picks_up_an_incident_that_was_already_open(server, tmp_path):  # noqa: F811
    server.mode = "down"
    cfg = make_cfg(tmp_path, watch=True, target_base=server.base)
    watch.run_check(server.base, Store(cfg.db_path))         # 건이 생기기 전에 꺼진 지난 실행
    app = create_app(cfg)
    with TestClient(app):
        store = app.state.store
        assert wait_for(lambda: (store.ticket("LP-1") or {}).get("stage") == flow.HUMAN)
        assert len(store.tickets()) == 1


def test_the_closing_of_an_incident_is_written_on_its_latest_ticket(tmp_path):
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened(at=NOW)])                                     # LP-1 — 사람이 아직 안 닫았다
    agent.on_events(store, [opened(at=NOW + timedelta(hours=1))])                # 같은 사고가 다시 열림 → LP-2
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge())
    agent.close(store, "LP-2", outcome="처리함", note="", by="operator", now=NOW)
    agent.on_events(store, [{"at": iso(NOW + timedelta(hours=2)), "type": "closed", "key": "health-down",
                             "level": rules.DANGER, "text": ""}])
    assert [s["action"] for s in store.steps("LP-2")][-1] == "사고 해소"
    assert "사고 해소" not in [s["action"] for s in store.steps("LP-1")]


def test_incident_keys_are_matched_exactly_not_as_patterns(tmp_path):
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened(key="health-down")])
    agent.on_events(store, [{"at": iso(NOW), "type": "closed", "key": "health%", "level": rules.DANGER, "text": ""}])
    assert "사고 해소" not in [s["action"] for s in store.steps("LP-1")]


# ── 서버 밖으로 나가는 것 ──
def test_past_tickets_never_go_to_the_model(server, tmp_path):  # noqa: F811
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened(at=NOW - timedelta(days=1))])
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge())               # AI 가 꺼져 있던 때의 건
    agent.close(store, "LP-1", outcome="처리함", note="담당자메모-밖으로-나가면-안-된다", by="operator", now=NOW)
    agent.on_events(store, [opened()])
    ai = llm.Ai(model="claude-opus-5-6", api_key=SECRET, base_url=server.base)
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge(), ai=ai)
    report = {s["title"]: s["lines"] for s in store.ticket("LP-2")["report"]["sections"]}
    assert any("담당자메모" in line for line in report["비슷한 과거 요청"])       # 화면의 리포트에는 있다
    prompt = server.posts[0]["json"]["messages"][0]["content"]
    assert "담당자메모" not in prompt and "LP-1" not in prompt and "비슷한 과거 요청" not in prompt
    assert "그때의 점검 기록" in prompt


def test_the_form_says_what_leaves_the_server_without_promising_forever(app_at):
    client, _ = app_at
    html = client.get("/requests").text
    assert "지금은 적은 내용이 엘컴에이전트 서버 밖으로 나가지 않는다" in html
    assert "AI 분석을 켜면" in html and "닫힌 건은 보내지 않는다" in html


def test_with_ai_on_the_intent_gate_says_approving_sends_this_ticket_out(server, tmp_path):  # noqa: F811
    app = create_app(make_cfg(tmp_path, ai=False))
    app.state.ai = llm.Ai(model="claude-opus-5-6", api_key=SECRET, base_url=server.base)
    client = login(app)
    client.post("/requests", data={"title": "생산일보 저장할 때 오류가 납니다"})
    assert "AI 모델(외부 서비스)로 간다" in client.get("/requests/LP-1").text
    assert server.posts == []                                # 승인 전에는 아무것도 보내지 않는다
    client.post("/requests/LP-1/intent", data={"decision": "approve", "kind": ""})
    assert len(server.posts) == 1


def test_with_ai_off_the_intent_gate_does_not_mention_a_model(app_at):
    client, _ = app_at
    client.post("/requests", data={"title": "생산일보 저장할 때 오류가 납니다"})
    assert "외부 서비스" not in client.get("/requests/LP-1").text


# ── 로그인 없이는 아무것도 바뀌지 않는다 ──
@pytest.mark.parametrize("path, data", [
    ("/requests", {"title": "x"}),
    ("/requests/LP-1/intent", {"decision": "approve"}),
    ("/requests/LP-1/close", {"outcome": "처리함"}),
    ("/requests/LP-1/retry", {}),
])
def test_posts_without_login_go_to_login_and_change_nothing(tmp_path, path, data):
    app = create_app(make_cfg(tmp_path))
    store = app.state.store
    agent.on_events(store, [opened()])
    before = (store.ticket("LP-1"), store.steps("LP-1"))
    r = TestClient(app, follow_redirects=False).post(path, data=data)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert len(store.tickets()) == 1 and (store.ticket("LP-1"), store.steps("LP-1")) == before


# ── 화면의 작은 것들 ──
def test_a_cost_missing_for_some_steps_is_shown_as_at_least(tmp_path):
    assert views.money(0.012, 1500, partial=True) == "$0.0120 이상 (일부 단가 모름)"
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened()])
    step = dict(at=iso(NOW), actor="에이전트", stage=flow.ANALYSIS, action="AI 분석", text="", turn=1)
    store.add_step("LP-1", tokens_in=1000, tokens_out=100, cost_usd=0.006, **step)
    store.add_step("LP-1", tokens_in=1000, tokens_out=100, cost_usd=None, **step)      # 단가 표에 없는 모델
    assert store.usage_since(NOW - timedelta(hours=1))["unpriced"] == 1
    assert views.request_view(store, "LP-1", NOW)["totals"]["cost"] == "$0.0060 이상 (일부 단가 모름)"
    figures = dict(views.control_view(store, NOW, ai_on=True, ai_model="m")["figures"])
    assert figures["오늘 AI 사용"] == "2,200 토큰 · $0.0060 이상 (일부 단가 모름)"


def test_tokens_spent_today_are_shown_even_after_ai_is_turned_off(tmp_path):
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened()])
    store.add_step("LP-1", at=iso(NOW), actor="에이전트", stage=flow.ANALYSIS, action="AI 분석", text="", turn=1,
                   tokens_in=1000, tokens_out=100, cost_usd=0.006)
    figures = dict(views.control_view(store, NOW, ai_on=False, ai_model="m")["figures"])
    assert figures["오늘 AI 사용"] == "1,100 토큰 · $0.0060 (지금은 꺼짐)"
    empty = dict(views.control_view(Store(tmp_path / "e.db"), NOW, ai_on=False, ai_model="m")["figures"])
    assert empty["오늘 AI 사용"] == "꺼짐"


def test_a_request_rejected_at_the_gate_does_not_show_later_stages_as_done(app_at):
    client, _ = app_at
    client.post("/requests", data={"title": "생산일보 저장할 때 오류가 납니다"})
    client.post("/requests/LP-1/intent", data={"decision": "reject", "note": "전화로 답함"})
    html = client.get("/requests/LP-1").text
    assert html.count('class="flow-done') == 3               # 접수 · 의도 확인 · 완료
    assert html.count('class="flow-skip') == 2 and html.count("하지 않음 (반려)") == 2     # 분석 · 사람 처리


def test_an_error_page_does_not_refresh_itself_into_a_post_only_address(app_at):
    client, store = app_at
    agent.on_events(store, [opened()])                       # 접수 — 에이전트 차례라 상세 화면은 새로 고쳐진다
    assert 'http-equiv="refresh"' in client.get("/requests/LP-1").text
    r = client.post("/requests/LP-1/close", data={"outcome": "처리함"})
    assert r.status_code == 409 and 'http-equiv="refresh"' not in r.text


@pytest.mark.parametrize("path, data", [
    ("/requests/LP-1/intent", {"decision": "reject", "note": "가" * 501}),
    ("/requests/LP-2/close", {"outcome": "처리함", "note": "가" * 501}),
])
def test_a_note_that_is_too_long_is_refused_not_cut(app_at, path, data):
    client, store = app_at
    client.post("/requests", data={"title": "생산일보 저장할 때 오류가 납니다"})        # LP-1 → 의도 확인
    agent.on_events(store, [opened()])
    agent.run_ready(store, now=lambda: NOW, knowledge=client.app.state.knowledge)       # LP-2 → 사람 처리
    key = path.split("/")[2]
    before = store.ticket(key)["stage"]
    r = client.post(path, data=data)
    assert r.status_code == 422 and "500자" in r.text and store.ticket(key)["stage"] == before


def test_the_report_words_an_expired_certificate_like_the_status_page(tmp_path):
    store = Store(tmp_path / "l.db")
    store.add_check({"at": iso(NOW - timedelta(minutes=5)), "up": True, "status": 200, "ms": 200, "error": "",
                     "cert_days": -3, "cert_error": ""})
    agent.on_events(store, [opened()])
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge())
    state = {s["title"]: s["lines"] for s in store.ticket("LP-1")["report"]["sections"]}["지금 서비스 상태"]
    assert "인증서: 만료 3일 지남" in state and not any("-3일" in line for line in state)


def test_enter_in_the_reject_reason_cannot_approve(app_at):
    client, _ = app_at
    client.post("/requests", data={"title": "생산일보 저장할 때 오류가 납니다"})
    forms = [f.split("</form>")[0] for f in client.get("/requests/LP-1").text.split("<form")[1:]]
    gate = [f for f in forms if 'action="/requests/LP-1/intent"' in f]
    assert len(gate) == 2                                    # 승인 폼 · 반려 폼
    reason = next(f for f in gate if 'name="note"' in f)
    assert 'value="reject"' in reason and 'value="approve"' not in reason


def test_a_slow_turn_does_not_freeze_other_requests(tmp_path, monkeypatch):
    app = create_app(make_cfg(tmp_path))                     # 감시 꺼짐 — 턴이 요청 안에서 돈다
    served, seen = threading.Event(), []

    def slow(store, **kwargs):
        seen.append(served.wait(2))                          # 이 턴이 도는 동안 다른 요청이 답을 받았는가
        return 0

    monkeypatch.setattr(agent, "run_ready", slow)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            assert (await c.post("/login", data={"username": "operator", "password": PASSWORD})).status_code == 303
            posting = asyncio.create_task(c.post("/requests", data={"title": "생산일보 저장할 때 오류가 납니다"}))
            await asyncio.sleep(0.2)
            assert (await c.get("/health")).status_code == 200
            served.set()
            assert (await posting).status_code == 303

    asyncio.run(scenario())
    assert seen == [True]
