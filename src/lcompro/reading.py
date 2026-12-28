"""요청 읽기 — 요청 문장에서 그 유형의 처리에 필요한 것을 찾고, 빠진 것을 적는다. 낱말 규칙이고 AI 를 쓰지 않는다.

참고 문서의 흐름에서 에이전트가 맨 먼저 하는 「요청 이해 · 요구사항 정리」 를 읽기 전용으로 옮긴 것이다.
낱말 표는 가설이다 — 틀릴 수 있어 리포트 첫 줄에 그렇게 적는다. 빠진 것은 사람이 요청자에게 묻는다.
"""
from __future__ import annotations

import re

# 엘컴화인 MES 의 업무 낱말 (업무 흐름과 메뉴 이름에서 — 가설)
DOMAINS = ("생산의뢰", "수주", "생산지시", "작업지시", "불출", "자재", "입고", "생산일보", "검사일보", "품질", "재판정", "판정",
           "재고", "LOT", "출하", "수금", "미수", "대시보드", "보고서", "기준정보", "문서", "로그인", "권한", "알림")
PERIOD = re.compile(r"\d{4}-\d{1,2}(?:-\d{1,2})?|\d{4}년(?: ?\d{1,2}월)?|\d{1,2}월(?: ?\d{1,2}일)?|\d분기"
                    r"|오늘|어제|그제|이번 ?주|지난 ?주|이번 ?달|지난 ?달|올해|작년|상반기|하반기|월말|연말")
CLOCK = re.compile(r"\d{1,2}:\d{2}|\d{1,2}시(?: ?\d{1,2}분)?|오전|오후|아침|저녁|방금|조금 전")
FORMAT = re.compile(r"엑셀|xlsx|csv|pdf|인쇄|출력", re.IGNORECASE)
QUOTED = re.compile(r"[「“\"\']([^」”\"\']{2,60})[」”\"\']")
SEEN = re.compile(r"오류 화면|빈 화면|하얀 화면|흰 화면|멈춤|\b[45]\d\d\b")
NUMBER = re.compile(r"\b[A-Za-z]{1,6}-\d{3,}\b|\b\d{6,}\b")
CHANGE = re.compile(r"\S+에서 \S+로|\S+ ?(?:→|->) ?\S+")
REASON = re.compile(r"때문|위해|하려고|불편|필요")

NEEDS = {       # 유형 → 그 유형을 처리하려면 요청에 있어야 하는 것
    "문의 응답": ("대상 업무",),
    "데이터 추출": ("대상 업무", "기간", "받을 형식"),
    "데이터 수정": ("대상 업무", "대상 번호", "바꿀 내용"),
    "오류 처리": ("대상 업무", "언제", "보인 것"),
    "기능개선": ("대상 업무", "이유"),
}


def _all(pattern: re.Pattern, text: str) -> list[str]:
    seen: list[str] = []
    for match in pattern.finditer(text):
        word = match.group(1) if pattern.groups else match.group(0)
        if word not in seen:
            seen.append(word)
    return seen


def facts(text: str) -> dict[str, list[str]]:
    """문장에서 찾은 것 — 이름 → 찾은 낱말들. 못 찾은 이름은 없다."""
    domains = [d for d in DOMAINS if d.lower() in text.lower()]
    when = _all(PERIOD, text) + _all(CLOCK, text)
    found = {
        "대상 업무": domains,
        "기간": _all(PERIOD, text),
        "언제": when,
        "받을 형식": _all(FORMAT, text),
        "보인 것": _all(QUOTED, text) + _all(SEEN, text),
        "대상 번호": _all(NUMBER, text),
        "바꿀 내용": _all(CHANGE, text),
        "이유": _all(REASON, text),
    }
    return {name: words for name, words in found.items() if words}


def read(kind: str, title: str, body: str) -> list[str]:
    """리포트의 「요청에서 읽은 것」 — 찾은 것, 그리고 이 유형에 필요한데 요청에 없는 것."""
    found = facts(f"{title}\n{body}")
    needs = NEEDS.get(kind, ())
    lines = ["낱말 규칙으로 읽었다 — 틀릴 수 있다. 사람이 요청 문장과 맞춰 본다"]
    lines += [f"{name}: {', '.join(found[name])}" for name in needs if name in found]
    missing = [name for name in needs if name not in found]
    lines.append("요청에 없는 것 — 요청자에게 묻는다: " + ", ".join(missing) if missing
                 else "이 유형에 필요한 것이 다 적혀 있다")
    return lines
