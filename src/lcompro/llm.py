"""AI 분석 — 켜져 있을 때만(`LCOMPRO_AI=1`) 쓴다. 기본은 꺼짐이다.

모델에 가는 것: 지금 분석하는 건의 제목 · 내용, 그리고 분석이 모은 근거(엘컴에이전트 자신의 점검 기록 · 런북 문장 · 유형 안내).
가지 않는 것: 다른 건(「비슷한 과거 요청」 의 제목 · 처리 메모) — AI 가 꺼져 있을 때 적은 글이 나중에 나가지 않게 한다.
          운영계의 데이터 — 엘컴에이전트는 그것을 갖고 있지 않다.
모델은 도구를 받지 않는다. 글을 한 번 돌려줄 뿐이라, 켜도 「읽기 전용」 은 그대로다.

자격증명은 SDK 의 표준 경로로 읽는다(`ANTHROPIC_API_KEY` 등) — 엘컴에이전트의 코드 · 문서 · 기록에 싣지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_MODEL = "claude-opus-5-6"
BETA_FALLBACK = "server-side-fallback-2026-07-01"
MAX_TOKENS = 16000          # 생각하는 토큰까지 포함한 상한 — 낮게 잡으면 답이 잘린다
TIMEOUT_S = 90.0

# 1M 토큰당 USD (입력, 출력) — Anthropic 공개 단가 2026-12-10 기준. 표에 없는 모델의 비용은 적지 않는다(미확정).
PRICES = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}

SYSTEM = """당신은 엘컴화인 MES 의 운영 에이전트 「엘컴에이전트」 의 분석 담당이다.
지금 단계는 읽기 전용 분석이다 — 어떤 시스템에도 접속하거나 쓰지 않고, 받은 근거만 읽어 운영자가 볼 해설을 쓴다.

운영자는 이 글을 보고 무엇부터 확인할지 정한다. 그래서 다음이 중요하다.
- 받은 근거에 있는 것만 사실로 쓴다. 근거에 없는 원인 · 수치 · 서버 구성은 지어내지 않고, 모르면 「근거 없음」 이라고 쓴다.
- 추정은 추정이라고 밝히고, 그 추정을 확인하려면 사람이 무엇을 보면 되는지 적는다.
- 재시작 · 재배포 · 데이터 수정 같은 조치는 사람이 한다. 권할 수는 있지만 했다고 쓰지 않는다.

한국어 평문으로, 짧은 줄 여러 개로 쓴다(표 · 머리글 기호 없이). 「무슨 일로 보이는가」 「근거」 「사람이 먼저 확인할 것」 순서로 열두 줄 안쪽이면 충분하다."""


class AiError(Exception):
    """모델 호출이 실패했다 — 사람이 읽을 짧은 종류만 싣는다(키 · 응답 원문은 싣지 않는다)."""


@dataclass(frozen=True)
class Answer:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float | None


def _prompt(ticket: dict, sections: list[dict]) -> str:
    parts = [f"건 {ticket['key']} · 유형 {ticket['kind']} · 들어온 곳 {ticket['source']}",
             f"제목: {ticket['title']}"]
    if ticket["body"]:
        parts.append(f"내용:\n{ticket['body']}")
    parts.append("아래는 엘컴에이전트가 자기 기록에서 모은 근거다.")
    for section in sections:
        parts.append(f"[{section['title']}]\n" + "\n".join(f"- {line}" for line in section["lines"]))
    return "\n\n".join(parts)


class Ai:
    def __init__(self, *, model: str = DEFAULT_MODEL, api_key: str | None = None, base_url: str | None = None,
                 max_retries: int = 1):
        import anthropic                        # 꺼져 있으면 SDK 를 읽지도 않는다
        self._anthropic = anthropic
        self.model = model
        try:
            self._client = anthropic.Anthropic(api_key=api_key, base_url=base_url, timeout=TIMEOUT_S,
                                               max_retries=max_retries)
        except anthropic.AnthropicError as exc:         # 로그인 프로필이 깨졌을 때 등
            raise AiError(f"자격증명 · 설정을 읽지 못했다 ({type(exc).__name__})") from exc
        client = self._client
        if not (client.api_key or client.auth_token or client.credentials):
            # SDK 는 자격증명 없이도 만들어지고 부를 때에야 실패한다 — 그러면 켠 채로 뜬 뒤 건마다 실패한다
            raise AiError("자격증명 없음 — ANTHROPIC_API_KEY 를 주거나 `ant auth login` 으로 로그인한다")

    def explain(self, ticket: dict, sections: list[dict]) -> Answer:
        sdk = self._anthropic
        try:
            response = self._client.beta.messages.create(
                model=self.model, max_tokens=MAX_TOKENS, system=SYSTEM,
                output_config={"effort": "medium"},
                betas=[BETA_FALLBACK], fallbacks="default",      # 안전 분류기가 거절하면 서버가 다른 모델로 이어 간다
                messages=[{"role": "user", "content": _prompt(ticket, sections)}])
        except (sdk.AuthenticationError, sdk.PermissionDeniedError) as exc:
            raise AiError("인증 실패 — API 자격증명을 확인한다") from exc
        except sdk.RateLimitError as exc:
            raise AiError("호출 한도 초과") from exc
        except sdk.BadRequestError as exc:
            raise AiError("요청 거부 (400) — 모델 이름과 계정 설정을 확인한다") from exc
        except sdk.NotFoundError as exc:
            raise AiError("없는 모델 또는 주소 (404)") from exc
        except sdk.APIStatusError as exc:
            raise AiError(f"API 오류 ({exc.status_code})") from exc
        except sdk.APIConnectionError as exc:           # 시간 초과도 여기 든다
            raise AiError("연결 실패 또는 시간 초과") from exc
        except Exception as exc:  # noqa: BLE001 — 무엇으로 실패하든 규칙 기반 분석은 달려야 한다
            raise AiError(f"호출 실패 ({type(exc).__name__})") from exc
        if response.stop_reason == "refusal":
            raise AiError("모델이 답을 거절했다")
        text = "\n".join(block.text for block in response.content if block.type == "text").strip()
        if not text:
            raise AiError("빈 답")
        if response.stop_reason == "max_tokens":
            text += "\n(답이 길이 상한에서 잘렸다)"
        tokens_in, tokens_out = response.usage.input_tokens, response.usage.output_tokens
        price = PRICES.get(response.model)
        cost = None if price is None else tokens_in * price[0] / 1e6 + tokens_out * price[1] / 1e6
        return Answer(text=text, model=response.model, tokens_in=tokens_in, tokens_out=tokens_out, cost_usd=cost)
