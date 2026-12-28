"""AI 분석 연결부 — 기본은 꺼짐. 켜면 모은 근거를 모델에 넘겨 해설을 받고, 토큰과 비용을 기록한다.

테스트는 실제 API 를 부르지 않는다 — SDK 의 주소를 로컬 가짜 서버로 돌린다.
"""
from datetime import datetime, timezone

import pytest

from lcompro import agent, flow, llm, rules, settings
from lcompro.knowledge import Knowledge
from lcompro.store import Store, iso
from tests.fixtures import ai_message, server  # noqa: F401

NOW = datetime(2026, 12, 28, 5, 0, tzinfo=timezone.utc)
SECRET = "sk-test-not-a-real-key"
GOOD = {"LCOMPRO_TARGET_URL": "https://h.example:8441", "LCOMPRO_ADMIN_PASSWORD": "p" * 12,
        "LCOMPRO_SESSION_SECRET": "s" * 32}
TICKET = {"key": "LP-1", "kind": "장애", "source": "알람", "title": "[위험] health-down — /health 2회 연속 실패", "body": ""}
SECTIONS = [{"title": "그때의 점검 기록", "lines": ["점검 3회 중 실패 2회 (timeout 2)"]}]


def make_ai(server, **kw):  # noqa: F811
    return llm.Ai(model="claude-opus-5-6", api_key=SECRET, base_url=server.base, **kw)


def test_ai_is_off_by_default_and_on_only_when_asked():
    assert settings.load(GOOD).ai is False
    cfg = settings.load({**GOOD, "LCOMPRO_AI": "1"})
    assert (cfg.ai, cfg.ai_model) == (True, "claude-opus-5-6")
    assert settings.load({**GOOD, "LCOMPRO_AI": "1", "LCOMPRO_AI_MODEL": "claude-haiku-5-5"}).ai_model == "claude-haiku-5-5"
    with pytest.raises(settings.SettingsError) as exc:
        settings.load({**GOOD, "LCOMPRO_AI": "yes"})
    assert "LCOMPRO_AI" in str(exc.value)


def test_explain_sends_the_ticket_and_evidence_and_returns_text_with_usage(server):  # noqa: F811
    answer = make_ai(server).explain(TICKET, SECTIONS)
    assert answer.text.startswith("무슨 일로 보이는가") and answer.model == "claude-opus-5-6"
    assert (answer.tokens_in, answer.tokens_out) == (1200, 300)
    assert answer.cost_usd == pytest.approx(1200 * 4 / 1e6 + 300 * 20 / 1e6)      # Opus 5.6: $4 / $20 per MTok
    sent = server.posts[0]["json"]
    assert sent["model"] == "claude-opus-5-6" and "thinking" not in sent
    assert sent["output_config"] == {"effort": "medium"} and sent["fallbacks"] == "default"
    prompt = sent["messages"][0]["content"]
    assert "health-down" in prompt and "점검 3회 중 실패 2회 (timeout 2)" in prompt
    assert "읽기 전용" in sent["system"]


def test_unknown_model_price_is_left_undecided_not_guessed(server):  # noqa: F811
    server.ai = (200, ai_message("답", model="some-future-model"))
    assert make_ai(server).explain(TICKET, SECTIONS).cost_usd is None


@pytest.mark.parametrize("status, payload, word", [
    (401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}, "인증"),
    (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}, "요청 거부"),
    (200, ai_message("", stop_reason="refusal"), "거절"),
    (200, ai_message(""), "빈 답"),
])
def test_failures_become_a_named_error_without_the_key(server, status, payload, word):  # noqa: F811
    server.ai = (status, payload)
    with pytest.raises(llm.AiError) as exc:
        make_ai(server, max_retries=0).explain(TICKET, SECTIONS)
    assert word in str(exc.value) and SECRET not in str(exc.value)


def test_unreachable_api_is_a_named_error(closed_port=None):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ai = llm.Ai(model="claude-opus-5-6", api_key=SECRET, base_url=f"http://127.0.0.1:{port}", max_retries=0)
    with pytest.raises(llm.AiError) as exc:
        ai.explain(TICKET, SECTIONS)
    assert "연결" in str(exc.value)


def opened():
    return {"at": iso(NOW), "type": "opened", "key": "health-down", "level": rules.DANGER, "text": "/health 2회 연속 실패 (timeout)"}


def test_agent_attaches_the_ai_section_and_records_tokens_and_cost(server, tmp_path):  # noqa: F811
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened()])
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge(), ai=make_ai(server))
    t = store.ticket("LP-1")
    assert t["stage"] == flow.HUMAN and t["report"]["mode"] == "규칙 기반 분석 + AI 분석"
    ai_lines = {s["title"]: s["lines"] for s in t["report"]["sections"]}["AI 분석"]
    assert "사실 확인은 사람이 한다" in ai_lines[0] and "먼저 확인할 것: 앱 컨테이너" in ai_lines
    step = next(s for s in store.steps("LP-1") if s["action"] == "AI 분석")
    assert step["ok"] and (step["tokens_in"], step["tokens_out"]) == (1200, 300) and step["cost_usd"] > 0
    usage = store.usage_since(NOW)
    assert usage["tokens_in"] == 1200 and usage["cost_usd"] == pytest.approx(step["cost_usd"])


def test_ai_failure_is_shown_and_the_rule_based_report_is_still_attached(server, tmp_path):  # noqa: F811
    server.ai = (401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})
    store = Store(tmp_path / "l.db")
    agent.on_events(store, [opened()])
    agent.run_ready(store, now=lambda: NOW, knowledge=Knowledge(), ai=make_ai(server, max_retries=0))
    t = store.ticket("LP-1")
    sections = {s["title"]: s["lines"] for s in t["report"]["sections"]}
    assert t["stage"] == flow.HUMAN and t["report"]["mode"] == "규칙 기반 분석 (AI 분석 실패)"
    assert "AI 분석 실패 — 인증" in sections["AI 분석"][0] and "지금 서비스 상태" in sections
    assert any(not s["ok"] and s["action"] == "AI 분석" for s in store.steps("LP-1"))
