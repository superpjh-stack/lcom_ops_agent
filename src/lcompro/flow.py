"""요청의 흐름 — 단계 · 유형 · 누구 차례인가. 순수한 값과 규칙뿐이다(기록 · 화면 없음).

참고 문서(docs/reference/2026-12-23-aiops-24h-agent.md)의 「티켓마다 에이전트 하나 · 사람은 승인 지점만」 을 옮긴 것.
엘컴에이전트는 지금 도입 1단계다 — 모든 요청 · 알람에 분석 리포트만 달고, 운영 시스템에는 아무것도 쓰지 않는다.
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


DID, SKIPPED, LEFT = "함", "건너뜀", "확인 안 함"
TASK_STATES = (DID, SKIPPED)
CLOSING = "닫기"


@dataclass(frozen=True)
class Task:
    """처리 절차의 한 걸음 — 지금(1단계)은 전부 사람이 하고, 한 것을 건에 표시한다."""
    key: str
    name: str
    detail: str
    later: str = ""         # 다음 단계에서 에이전트가 맡게 될 몫 (참고 문서의 표 — 아직 안 한다). 비면 계속 사람
    optional: bool = False  # 안 해도 「확인 안 함」 으로 세지 않는다


@dataclass(frozen=True)
class Kind:
    name: str
    now_human: str      # 지금(1단계) 사람이 하는 일 — 에이전트는 분석 리포트만 단다
    agent: str          # 다음 단계에서 에이전트가 하게 될 일 (참고 문서의 표 — 아직 안 한다)
    human: str          # 그때 사람이 하는 일
    initial: str        # 참고 문서가 말하는 초기 자동화 수준
    tasks: tuple[Task, ...] = ()    # 분석 뒤 사람이 밟는 절차 — 참고 문서의 흐름 A · B · C · E 를 옮긴 초안(가설)
    no_step: str = ""   # 참고 문서의 흐름에는 있지만 엘컴에이전트에 없는 걸음과 그 이유


KINDS = {k.name: k for k in (
    Kind("문의 응답", "리포트의 런북 · 비슷한 과거 요청을 보고 답한다",
         "과거 답변 · 런북을 찾아 답변 초안과 근거를 쓴다", "확인한 뒤 답한다", "초안 → 반복 유형 자동 발송",
         tasks=(
             Task("find", "근거 찾기", "리포트의 런북 · 비슷한 과거 요청 · 사용 안내서에서 답의 근거를 찾는다", "과거 답변 · 런북 검색"),
             Task("answer", "답변 쓰기", "근거를 붙여 답을 쓴다", "답변 초안"),
             Task("send", "요청자에게 답하기", "내용을 확인한 뒤 요청자에게 전한다"),
             Task("keep", "지식에 남기기", "되풀이될 질문이면 지식 폴더에 옮겨 적는다", optional=True),
         )),
    Kind("데이터 추출", "MES 화면의 내려받기로 뽑아 전달한다",
         "조회용 뷰의 조회문을 쓰고 실행해 결과 파일을 붙인다", "결과를 확인한 뒤 전달한다", "실행까지 자동",
         tasks=(
             Task("scope", "조건 확정", "기간 · 대상 · 받을 형식을 요청자와 맞춘다 — 리포트의 「요청에서 읽은 것」 에 빠진 것이 적혀 있다"),
             Task("extract", "데이터 뽑기", "권한이 있는 사람이 MES 화면의 조회 · 내려받기로 뽑는다", "조회문 작성 · 실행"),
             Task("review", "결과 검토", "건수 · 기간이 요청과 맞는지, 넘기면 안 되는 정보가 없는지 본다"),
             Task("deliver", "요청자에게 전달", "확인한 결과를 요청자에게 전한다"),
         )),
    Kind("데이터 수정", "MES 화면에서 고친다 — 화면으로 못 고치는 것은 전산 관리자가 정한다",
         "수정 스크립트 · 영향 건수 · 되돌리기 스크립트를 쓴다", "검토한 뒤 실행을 승인한다", "초안만",
         tasks=(
             Task("target", "대상 · 영향 확인", "무엇을 무엇으로 바꾸는지, 몇 건이 바뀌는지 확인한다", "영향 건수 계산"),
             Task("rollback", "되돌릴 방법 준비", "바꾸기 전 값을 적어 둔다", "되돌리기 스크립트 초안"),
             Task("approve", "실행 승인", "검토하고 실행을 승인한다"),
             Task("apply", "고치기", "MES 화면에서 고친다 — 화면으로 못 고치는 것은 전산 관리자가 정한다", "수정 스크립트 초안"),
             Task("verify", "결과 확인", "바뀐 값과 건수가 승인한 대로인지 본다"),
         )),
    Kind("오류 처리", "재현하고 원인을 찾아 고친다",
         "원인을 분석하고 수정 코드 · 테스트를 써 변경 요청(PR)을 올린다", "변경 요청을 검토하고 배포한다", "변경 요청까지 자동",
         tasks=(
             Task("reproduce", "재현", "요청에 적힌 순서대로 해 보아 같은 오류가 나는지 본다"),
             Task("cause", "원인 찾기", "어디서 왜 나는지 찾는다", "원인 분석"),
             Task("fix", "고치기 · 테스트", "고치고, 다시 나지 않는지 테스트로 확인한다", "수정 코드 · 테스트 · 변경 요청"),
             Task("review", "검토", "변경을 다른 눈으로 본다"),
             Task("deploy", "배포", "운영계에 올린다 — 사람만 한다"),
             Task("report", "완료 보고", "요청자에게 고쳤다고 알린다"),
         )),
    Kind("기능개선", "현업과 합의하고, 정본 · 결정 대장에 없는 것은 결정부터 받는다",
         "영향도를 분석하고 설계서 초안을 쓴 뒤, 합의되면 구현해 변경 요청을 올린다", "현업과 합의하고 검토 · 배포한다", "설계 초안부터",
         tasks=(
             Task("require", "요구사항 정리", "무엇이 왜 필요한지 요청자와 맞춘다"),
             Task("design", "설계", "어떻게 바꿀지 적는다", "설계서 초안"),
             Task("impact", "영향 점검", "정본(기획서) · 결정 대장에 있는 것인지, 어느 화면 · 데이터가 바뀌는지 본다", "영향도 분석"),
             Task("agree", "설계 승인", "현업과 합의한다 — 정본에 없는 것은 결정부터 받는다"),
             Task("next", "다음 단계 안내", "구현 · 배포를 언제 어떻게 할지 요청자에게 알린다"),
         )),
    Kind(ALARM, "원인을 확인하고 조치한 뒤 닫는다 (재시작 · 재배포는 사람)",
         "알람을 받아 장애 건을 만들고 1차 분석한다 (지금 하고 있다)", "원인을 확인하고 조치한 뒤 닫는다", "1차 분석까지 자동",
         tasks=(
             Task("look", "원인 살피기", "리포트에 실린 런북의 확인 순서대로 본다"),
             Task("act", "조치", "재시작 · 재배포 같은 조치는 사람이 한다"),
             Task("recover", "해소 확인", "감시가 사고를 닫았는지 본다 — 닫히면 감시가 이 칸을 채운다"),
             Task("writeup", "장애 정리", "원인 · 조치 · 다시 나지 않게 할 일을 적고 런북에 옮긴다"),
         ),
         no_step="당번 호출 — 없음 (알림 미정 · 설계 §11)"),
)}
REQUEST_KINDS = tuple(name for name in KINDS if name != ALARM)     # 요청자가 고를 수 있는 유형


def tasks_left(kind: str, states: dict[str, str]) -> list[Task]:
    """아직 「함」 도 「건너뜀」 도 아닌 절차 — 안 해도 되는 것(optional)은 세지 않는다."""
    return [t for t in KINDS[kind].tasks if not t.optional and states.get(t.key) not in TASK_STATES]


def whose_turn(stage: str) -> str:
    if stage in AGENT_STAGES:
        return "에이전트"
    return "사람" if stage in HUMAN_STAGES else ""
