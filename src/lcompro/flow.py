"""요청의 흐름 — 단계 · 유형 · 누구 차례인가. 순수한 값과 규칙뿐이다(기록 · 화면 없음).

참고 문서(docs/reference/2026-12-23-aiops-24h-agent.md)의 「티켓마다 에이전트 하나 · 사람은 승인 지점만」 을 옮긴 것.
엘컴프로는 지금 도입 1단계다 — 모든 요청 · 알람에 분석 리포트만 달고, 운영 시스템에는 아무것도 쓰지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass

STEP = "STEP 1 · 읽기 전용 분석"

RECEIVED, INTENT, ANALYSIS, HUMAN, DONE, STUCK = "접수", "의도 확인", "분석", "사람 처리", "완료", "멈춤"
BOARD = (RECEIVED, INTENT, ANALYSIS, HUMAN, DONE)       # 관제 화면의 칸 순서 (멈춤은 따로 보인다)
AGENT_STAGES = (RECEIVED, ANALYSIS)                      # 에이전트가 깨어나 한 턴 일하는 단계
HUMAN_STAGES = (INTENT, HUMAN, STUCK)                    # 사람의 결정을 기다리는 단계
WAITING_FOR = {INTENT: "의도 확인 — 승인 · 유형 고치기 · 반려", HUMAN: "분석을 보고 처리한 뒤 닫기",
               STUCK: "에이전트가 멈췄다 — 기록을 보고 다시 시키기"}

REQUEST, ALARM_SOURCE = "요청", "알람"
ALARM = "장애"
OUTCOMES = ("처리함", "반려", "중복")
MAX_ATTEMPTS = 3


class NotAllowed(Exception):
    """지금 단계에서 할 수 없는 일 — 사람이 읽을 문장을 싣는다."""


@dataclass(frozen=True)
class Kind:
    name: str
    now_human: str      # 지금(1단계) 사람이 하는 일 — 에이전트는 분석 리포트만 단다
    agent: str          # 다음 단계에서 에이전트가 하게 될 일 (참고 문서의 표 — 아직 안 한다)
    human: str          # 그때 사람이 하는 일
    initial: str        # 참고 문서가 말하는 초기 자동화 수준


KINDS = {k.name: k for k in (
    Kind("문의 응답", "리포트의 런북 · 비슷한 과거 요청을 보고 답한다",
         "과거 답변 · 런북을 찾아 답변 초안과 근거를 쓴다", "확인한 뒤 답한다", "초안 → 반복 유형 자동 발송"),
    Kind("데이터 추출", "MES 화면의 내려받기로 뽑아 전달한다",
         "조회용 뷰의 조회문을 쓰고 실행해 결과 파일을 붙인다", "결과를 확인한 뒤 전달한다", "실행까지 자동"),
    Kind("데이터 수정", "MES 화면에서 고친다 — 화면으로 못 고치는 것은 전산 관리자가 정한다",
         "수정 스크립트 · 영향 건수 · 되돌리기 스크립트를 쓴다", "검토한 뒤 실행을 승인한다", "초안만"),
    Kind("오류 처리", "재현하고 원인을 찾아 고친다",
         "원인을 분석하고 수정 코드 · 테스트를 써 변경 요청(PR)을 올린다", "변경 요청을 검토하고 배포한다", "변경 요청까지 자동"),
    Kind("기능개선", "현업과 합의하고, 정본 · 결정 대장에 없는 것은 결정부터 받는다",
         "영향도를 분석하고 설계서 초안을 쓴 뒤, 합의되면 구현해 변경 요청을 올린다", "현업과 합의하고 검토 · 배포한다", "설계 초안부터"),
    Kind(ALARM, "원인을 확인하고 조치한 뒤 닫는다 (재시작 · 재배포는 사람)",
         "알람을 받아 장애 건을 만들고 1차 분석한다 (지금 하고 있다)", "원인을 확인하고 조치한 뒤 닫는다", "1차 분석까지 자동"),
)}
REQUEST_KINDS = tuple(name for name in KINDS if name != ALARM)     # 요청자가 고를 수 있는 유형


def whose_turn(stage: str) -> str:
    if stage in AGENT_STAGES:
        return "에이전트"
    return "사람" if stage in HUMAN_STAGES else ""
