# 엘컴에이전트 지식 — 런북 · 처리 규칙

에이전트가 분석할 때 이 목록을 읽고, 건의 문장에 「낱말」 이 들어 있는 문서를 찾아 `## 확인 순서` 를 리포트에 싣는다.
문서를 더하려면 아래에 한 줄을 더한다 — `- [제목](경로) — 낱말: a, b, c`.
건을 닫으며 알게 된 것(원인 · 조치)은 여기 런북으로 옮겨 적는다. 그래야 다음 분석이 나아진다.

**모든 문서는 초안이다.** 엘컴화인 서버의 접속 방법 · 구성은 받은 적이 없어 `미확정` 으로 적혀 있다.

## 사고 런북

- [서비스가 응답하지 않는다 (health-down)](runbooks/health-down.md) — 낱말: health-down, 접속이 안, 안 열, 먹통, 로그인이 안, 502, 503, 504
- [응답이 느리다 (health-slow)](runbooks/health-slow.md) — 낱말: health-slow, 느려, 느립, 오래 걸, 로딩
- [인증서 만료가 가깝다 (cert-expiry)](runbooks/cert-expiry.md) — 낱말: cert-expiry, 인증서, 보안 경고, 안전하지 않
- [인증서를 확인하지 못한다 (cert-check-failed)](runbooks/cert-check-failed.md) — 낱말: cert-check-failed
- [감시가 멈췄다 (감시 공백)](runbooks/watch-gap.md) — 낱말: 감시 공백, 감시가 멈, 점검이 멈

## 처리 규칙

- [요청 유형별로 누가 무엇을 하는가](request-types.md) — 낱말: 추출, 엑셀, 수정해, 고쳐, 정정, 추가해, 개선, 오류, 에러, 어떻게, 문의
