"""화면에 넘길 값 만들기 — 기록을 읽어 `summary` 로 계산하고, 템플릿이 그리기만 하게 글자와 좌표까지 정한다.

없는 값은 `미수집`, 감시가 돌지 않은 구간은 「정상」 이 아니라 「감시 공백」 이다.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from . import flow, summary
from .store import Store

MISSING = "미수집"
PENDING = "미수집 (MES 운영 창구 없음 — 2단계)"
STATE = {   # summary.overall 의 값 → (화면 글자, CSS 클래스)
    "정상": ("정상 운영 중", "ok"),
    "주의": ("주의", "warn"),
    "장애": ("장애", "danger"),
    "감시 공백": ("감시 공백 — 점검이 멈췄다", "gap"),
    "미수집": ("미수집 — 아직 점검 기록이 없다", "none"),
}
REPORT_DAYS = 30
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

# 응답 시간 그래프의 좌표계 (SVG viewBox)
W, H, LEFT, RIGHT, TOP, BOTTOM = 720, 200, 48, 12, 12, 28


def kst(value: str | datetime) -> datetime:
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return moment.astimezone(summary.KST)


def hm(value: str | datetime) -> str:
    return kst(value).strftime("%H:%M")


def mdhm(value: str | datetime) -> str:
    return kst(value).strftime("%m-%d %H:%M")


def duration(start: str | datetime, end: str | datetime) -> str:
    minutes = max(0, int((kst(end) - kst(start)).total_seconds() // 60))
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days}일 {hours}시간"
    return f"{hours}시간 {mins}분" if hours else f"{mins}분"


def event_line(event: dict) -> str:
    kind, key, level, text = event["type"], event["key"], event["level"], event["text"]
    if kind == "opened":
        return f"열림 [{level}] {key} — {text}"
    if kind == "closed":
        return f"닫힘 {key}"
    if kind == "level":
        return f"수준 변경 [{level}] {key} — {text}"
    if kind == "watch-error":
        return f"감시 오류 — {text}"
    return f"{kind} {key} {text}".strip()


def cert_text(check: dict | None) -> str:
    if check is None:
        return MISSING
    days, error = check["cert_days"], check["cert_error"]
    if days is not None:
        return f"{days}일 남음" if days >= 0 else f"만료 {-days}일 지남"
    return f"확인 실패 ({error})" if error else MISSING


def percent(value: float | None) -> str:
    return MISSING if value is None else f"{value:.1f}%"


def chart(rows: list[dict]) -> dict:
    """시각별 중앙값 꺾은선 — 값 없는 시각에서 선을 끊는다. 표와 같은 `rows` 에서 만든다."""
    values = [r["median_ms"] for r in rows if r["median_ms"] is not None]
    top = max([100, *values])
    step = (W - LEFT - RIGHT) / max(1, len(rows) - 1)
    points, segments, current = [], [], []
    for i, row in enumerate(rows):
        if row["median_ms"] is None:
            if current:
                segments.append(current)
            current = []
            continue
        x = round(LEFT + i * step, 1)
        y = round(TOP + (H - TOP - BOTTOM) * (1 - row["median_ms"] / top), 1)
        points.append({"x": x, "y": y, "hour": row["label"], "ms": row["median_ms"]})
        current.append(f"{x},{y}")
    if current:
        segments.append(current)
    return {
        "w": W, "h": H, "left": LEFT, "right": W - RIGHT, "top": TOP, "bottom": H - BOTTOM, "max": top,
        "points": points,
        "lines": [" ".join(s) for s in segments if len(s) > 1],
        "ticks": [{"x": round(LEFT + i * step, 1), "label": r["label"]} for i, r in enumerate(rows) if i % 3 == 0],
    }


def status_view(store: Store, now: datetime) -> dict:
    last = store.last_check()
    open_now = store.open_incidents()
    label, css = STATE[summary.overall(last, open_now, now)]
    today_start, _ = summary.day_bounds(now.astimezone(summary.KST).date())
    month = store.checks_between(now - timedelta(days=30), now + timedelta(seconds=1))

    def since(moment: datetime) -> list[dict]:
        text = moment.astimezone(summary.KST)
        return [c for c in month if kst(c["at"]) >= text]

    day = since(now - timedelta(hours=24))
    rows = summary.hourly(since(now - timedelta(hours=25)), now, 24)
    first = store.first_check()
    gap_text = MISSING
    if first:                                            # 감시를 시작하기 전은 공백으로 세지 않는다
        start = max(now - timedelta(hours=24), kst(first["at"]))
        gap_text = f"{summary.gap_minutes(day, start, now)}분"
    recent = [{"when": mdhm(e["at"]), "text": event_line(e)} for e in store.recent_events(20)]
    return {
        "state": label, "state_css": css,
        "last": None if last is None else {
            "when": hm(last["at"]) if kst(last["at"]).date() == kst(now).date() else mdhm(last["at"]),
            "text": f"응답 {last['ms']}ms" if last["up"] else f"실패 ({last['error']})"},
        "uptime": [(label, percent(summary.uptime(checks)), len(checks)) for label, checks in (
            ("오늘", since(today_start)), ("7일", since(now - timedelta(days=7))), ("30일", month))],
        "rows": rows, "chart": chart(rows),
        "open_count": len(open_now), "cert": cert_text(last), "gap": gap_text,
        "waiting_count": len(store.tickets(stages=flow.HUMAN_STAGES)),
        "pending": PENDING, "recent": recent,
    }


def incidents_view(store: Store, now: datetime) -> dict:
    rows = store.incidents(50)
    opened = [{**i, "opened": mdhm(i["opened_at"]), "duration": duration(i["opened_at"], now)}
              for i in rows if i["closed_at"] is None]
    closed = [{**i, "opened": mdhm(i["opened_at"]), "closed": mdhm(i["closed_at"]),
               "duration": duration(i["opened_at"], i["closed_at"])} for i in rows if i["closed_at"] is not None]

    first = store.first_check()
    gaps = None                                          # None = 미수집 (점검 기록이 없다)
    if first:
        start = max(now - timedelta(days=7), kst(first["at"]))
        week = store.checks_between(start, now + timedelta(seconds=1))
        gaps = [f"{mdhm(a)}~{mdhm(b)} ({duration(a, b)})" for a, b in summary.gaps(week, start, now)]

    today = now.astimezone(summary.KST).date()
    oldest = today - timedelta(days=REPORT_DAYS - 1)
    counts: dict[date, int] = {}
    for check in store.checks_between(summary.day_bounds(oldest)[0], now + timedelta(seconds=1)):
        day = kst(check["at"]).date()
        counts[day] = counts.get(day, 0) + 1
    reports = []
    for i in range(REPORT_DAYS):
        day = today - timedelta(days=i)
        expected = summary.daily(day, [], [], {}, now=now)["expected"]
        reports.append({"day": day.isoformat(), "checks": counts.get(day, 0), "expected": expected})
    return {"open": opened, "closed": closed, "gaps": gaps, "reports": reports}


def report_view(store: Store, day_text: str, now: datetime) -> dict | None:
    """형식이 틀리거나 없는 날짜면 None."""
    if not DAY_RE.fullmatch(day_text):
        return None
    try:
        day = date.fromisoformat(day_text)
    except ValueError:
        return None
    start, end = summary.day_bounds(day)
    d = summary.daily(day, store.checks_between(start, end), store.events_between(start, end),
                      store.open_incidents(), now=now)

    def clock(moment: datetime, closing: bool = False) -> str:
        return "24:00" if closing and moment.date() > day else moment.strftime("%H:%M")

    cert = MISSING
    if d["checks"]:
        if d["cert_days"] is not None:
            cert = f"만료까지 {d['cert_days']}일" if d["cert_days"] >= 0 else f"만료 {-d['cert_days']}일 지남"
        elif d["cert_error"]:
            cert = f"확인 실패 ({d['cert_error']})"
    return {
        "day": day.isoformat(), "d": d, "cert": cert, "pending": PENDING,
        "gaps": [f"{clock(a)}~{clock(b, True)} ({m}분)" for a, b, m in d["gaps"]],
        "events": [{"when": hm(e["at"]), "text": event_line(e)} for e in d["events"] if e["type"] != "watch-error"],
        "prev": (day - timedelta(days=1)).isoformat(), "next": (day + timedelta(days=1)).isoformat(),
    }


# ── 관제 · 요청 ──
DONE_SHOWN = 8
TITLE_MAX, BODY_MAX, NOTE_MAX = 120, 4000, 500


def ai_label(on: bool, model: str) -> str:
    return f"AI 분석 켜짐 ({model})" if on else "AI 분석 꺼짐 — 규칙 기반 분석만 한다"


def money(cost: float | None, tokens: int, *, partial: bool = False) -> str:
    """`partial` — 토큰을 쓴 기록 중 단가를 모르는 것이 있다. 적은 합계는 실제보다 적다."""
    if cost is not None:
        return f"${cost:.4f} 이상 (일부 단가 모름)" if partial else f"${cost:.4f}"
    return "미확정 (단가 모름)" if tokens else "—"


def _card(t: dict, now: datetime) -> dict:
    return {"key": t["key"], "kind": t["kind"] or "분류 전", "title": t["title"], "source": t["source"],
            "stage": t["stage"], "age": duration(t["created_at"], t["closed_at"] or now),
            "created": mdhm(t["created_at"]), "waiting": flow.WAITING_FOR.get(t["stage"], ""),
            "outcome": t["outcome"], "turn": flow.whose_turn(t["stage"])}


def control_view(store: Store, now: datetime, *, ai_on: bool, ai_model: str) -> dict:
    tickets = store.tickets(limit=500)
    today_start, _ = summary.day_bounds(now.astimezone(summary.KST).date())
    usage = store.usage_since(today_start)
    waiting = [_card(t, now) for t in reversed(tickets) if t["stage"] in flow.HUMAN_STAGES]     # 오래 기다린 것 먼저
    columns = []
    for stage in flow.BOARD:
        cards = [_card(t, now) for t in tickets if t["stage"] == stage]
        columns.append({"stage": stage, "count": len(cards), "who": flow.whose_turn(stage),
                        "cards": cards[:DONE_SHOWN] if stage == flow.DONE else cards})
    tokens = usage["tokens_in"] + usage["tokens_out"]
    spent = f"{tokens:,} 토큰 · {money(usage['cost_usd'], tokens, partial=bool(usage['unpriced']))}"
    if not ai_on:                                        # 오늘 켰다가 끈 날에도 쓴 것은 보인다
        spent = f"{spent} (지금은 꺼짐)" if tokens else "꺼짐"
    return {
        "waiting": waiting,
        "stuck": [_card(t, now) for t in tickets if t["stage"] == flow.STUCK],
        "columns": columns,
        "figures": [("열린 건", sum(1 for t in tickets if t["stage"] != flow.DONE)),
                    ("오늘 접수", sum(1 for t in tickets if kst(t["created_at"]) >= today_start)),
                    ("오늘 에이전트 턴", usage["turns"]),
                    ("오늘 AI 사용", spent)],
        "ai": ai_label(ai_on, ai_model), "step": flow.STEP, "kinds": list(flow.KINDS.values()),
        "refresh": any(t["stage"] in flow.AGENT_STAGES for t in tickets),
    }


def requests_view(store: Store, now: datetime, *, ai_on: bool, ai_model: str, error: str = "",
                  form: dict | None = None) -> dict:
    return {"rows": [_card(t, now) for t in store.tickets(limit=200)], "kinds": flow.REQUEST_KINDS,
            "ai_on": ai_on, "ai": ai_label(ai_on, ai_model), "error": error,
            "form": form or {"title": "", "body": "", "kind": ""}, "limits": (TITLE_MAX, BODY_MAX)}


def _stepper(t: dict) -> list[dict]:
    """단계 띠 — 지나온 단계 · 지금 단계 · 남은 단계, 그리고 이 건이 거치지 않은 단계."""
    at_stage = flow.BOARD.index(t["resume"] if t["stage"] == flow.STUCK else t["stage"])
    gate = flow.BOARD.index(flow.INTENT)
    done = t["stage"] == flow.DONE
    items = []
    for i, stage in enumerate(flow.BOARD):
        state, label = "todo", flow.whose_turn(stage)
        if not t["intent"] and i == gate and at_stage > gate:
            state, label = "skip", "건너뜀 (알람)"                    # 알람 건은 의도 확인을 건너뛴다
        elif done and t["outcome"] == "반려" and gate < i < at_stage:
            state, label = "skip", "하지 않음 (반려)"                  # 의도 확인에서 반려한 건은 분석하지 않았다
        elif i < at_stage or done:
            state = "done"
        elif i == at_stage:
            state = "now"
        items.append({"stage": stage, "who": flow.whose_turn(stage), "state": state, "label": label})
    return items


def request_view(store: Store, key: str, now: datetime, *, error: str = "", ai_on: bool = False) -> dict | None:
    t = store.ticket(key)
    if t is None:
        return None
    steps = store.steps(key)
    tokens_in, tokens_out = sum(s["tokens_in"] for s in steps), sum(s["tokens_out"] for s in steps)
    costs = [s["cost_usd"] for s in steps if s["cost_usd"] is not None]
    unpriced = any(s["cost_usd"] is None and s["tokens_in"] + s["tokens_out"] for s in steps)
    return {
        "t": {**_card(t, now), "body": t["body"], "requester": t["requester"], "intent": t["intent"],
              "note": t["note"], "report": t["report"], "kind_value": t["kind"],
              "closed": mdhm(t["closed_at"]) if t["closed_at"] else ""},
        "stepper": _stepper(t),
        "steps": [{"when": mdhm(s["at"]), "actor": s["actor"], "stage": s["stage"], "action": s["action"],
                   "text": s["text"], "ok": s["ok"],
                   "tokens": f"{s['tokens_in']:,} / {s['tokens_out']:,}" if s["tokens_in"] or s["tokens_out"] else "",
                   "cost": money(s["cost_usd"], s["tokens_in"] + s["tokens_out"]) if s["tokens_in"] or s["tokens_out"] else ""}
                  for s in steps],
        "totals": {"turns": t["turns"], "tokens": f"{tokens_in:,} / {tokens_out:,}",
                   "cost": money(sum(costs) if costs else None, tokens_in + tokens_out, partial=unpriced)},
        "kinds": flow.REQUEST_KINDS, "outcomes": flow.OUTCOMES, "note_max": NOTE_MAX, "error": error,
        "ai_on": ai_on,
        "refresh": t["stage"] in flow.AGENT_STAGES and not error,    # 오류 화면(POST 의 답)은 새로 고치지 않는다
    }
