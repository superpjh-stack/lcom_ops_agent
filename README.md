# 엘컴프로

엘컴화인 MES 의 **운영 에이전트**가 쓰는 전용 화면과 감시. MES 와는 별개의 앱 · 별개의 서버 · 별개의 DB 다.
설계 `../docs/superpowers/specs/2026-12-27-ops-agent-design.md` · 결정 `../decisions.md` D-540.

지금은 **1단계**다 — 운영계를 밖에서 5분마다 점검하고, 사람이 화면으로 본다.

## 하는 일

- 운영계의 `/health` 를 5분마다 읽어 생존 · 응답 시간 · 인증서 남은 일을 기록한다.
- 규칙으로 사고를 열고 닫는다(AI 없음).
  - 2회 연속 실패 또는 503 → 「위험」 · 3회 연속 3초 초과 → 「주의」
  - 인증서 21일 이하 「주의」 · 7일 이하 「위험」
- 화면 셋(로그인 필요): **서비스 상태** `/` · **사고·점검** `/incidents` · **일일 보고** `/reports/<날짜>`.
- 사고는 **해소됐다는 증거가 있을 때만** 닫는다 — 성공한 점검, 빠른 응답, 읽어 낸 인증서. 감시가 꺼졌다 돌아왔거나 인증서를 못 읽은 것은 해소가 아니다.
- 15분 넘게 점검이 없으면 화면 맨 위가 「감시 공백」 이 되고 `/health` 가 503 을 낸다.

## 하지 않는 일

- 운영계에 로그인하거나 쓰지 않는다. 읽기 요청(`GET /health` · TLS 핸드셰이크)만 보낸다.
- MES 의 코드 · DB · 화면을 바꾸지 않는다.
- 알림을 밀어 보내지 않는다 — 화면을 열어야 보인다(다음 단계).
- MES 안에서만 알 수 있는 값(배포 버전 · 오류 · 백업 · DB 용량 · 요청)은 `미수집` 이다(2단계 — MES 운영 창구).

## 설정

값은 저장소에 적지 않는다. `.env`(이 폴더 · gitignore)나 서버의 환경 칸에 넣는다. 이름은 `.env.example`.

| 이름 | 필수 | 기본 | 뜻 |
|---|---|---|---|
| `LCOMPRO_TARGET_URL` | ○ | — | 운영계 주소. 브라우저 주소를 화면 경로째 붙여도 서버 주소만 쓴다 |
| `LCOMPRO_ADMIN_PASSWORD` | ○ | — | 운영자 비밀번호 — 12자 이상. 기본 비밀번호는 없다 |
| `LCOMPRO_SESSION_SECRET` | ○ | — | 세션 서명 비밀 — 32자 이상 난수 |
| `LCOMPRO_ADMIN_USER` | | `operator` | 운영자 아이디 |
| `LCOMPRO_DB_PATH` | | `data/lcompro.db` | 기록 파일(SQLite) |
| `LCOMPRO_ENV` | | `dev` | `prod` 면 세션 쿠키를 HTTPS 에서만 보낸다 |
| `LCOMPRO_WATCH` | | `1` | `0` 이면 감시를 띄우지 않는다 |

필수 셋이 빠지거나 짧으면 서버가 뜨지 않고 그 이름을 전부 말한다.
난수 만들기: `uv run python -c "import secrets; print(secrets.token_urlsafe(32))"`

## 로컬에서 띄우기

```bash
cd lcompro
uv run pytest -q                                                    # 테스트 (운영계에 요청하지 않는다)
set -a; . ./.env; set +a                                            # 설정 읽기
uv run uvicorn --factory lcompro.web:create_app --port 8060
```

`http://127.0.0.1:8060` → 로그인 → 서비스 상태. 같은 IP 에서 15분 안에 5번 틀리면 15분 잠긴다.

## 서버에 올리기 (사람이 한다)

1. **MES 와 다른 서버**를 고른다 — 같은 서버면 그 서버가 죽을 때 감시도 함께 죽는다.
2. 이 폴더를 서버에 두고 `.env` 에 필수 셋을 넣는다.
3. `docker compose up -d --build` → `curl -s localhost:8060/health` 가 `{"ok":true,"watch":"정상"}`.
4. HTTPS 앞단(프록시) 뒤에 둔다. compose 는 평문 포트를 `127.0.0.1` 에만 연다(`LCOMPRO_ENV=prod` 에서는 쿠키가 HTTPS 에서만 간다).
   - 프록시가 컨테이너에 붙는 주소를 `LCOMPRO_PROXY_IPS` 에 넣는다(보통 Docker 게이트웨이). 그 주소가 보낸 `X-Forwarded-For` 만 믿는다.
   - 프록시는 `X-Forwarded-For` 를 **덧붙이지 말고 덮어써야** 한다 — 덧붙이면 접속자가 적어 보낸 값이 맨 앞에 남아 로그인 잠금을 속일 수 있다.
   - `LCOMPRO_PROXY_IPS` 를 비워 두면 전달 헤더를 믿지 않는다. 잠금은 걸리지만 프록시를 거친 접속이 전부 한 IP 로 보인다.
5. 엘컴프로 자신을 누가 보는가: `/health` 가 503 이면 감시가 멈춘 것이다. 컨테이너는 unhealthy 로 보인다.

## 구조

| 파일 | 맡은 일 |
|---|---|
| `probe.py` | 관측 — `/health` · 응답 시간 · 인증서 |
| `rules.py` | 판정 — 사고 찾기 · 열기/닫기. **기준 수치는 여기 상수 한 곳**(가설 — 2주 운영 뒤 조정) |
| `store.py` | 기록 — SQLite (`checks` · `incidents` · `events` · `logins`) |
| `watch.py` | 점검 한 번과 감시 스레드 |
| `summary.py` | 가동률 · 감시 공백 · 일일 요약 계산 |
| `views.py` · `web.py` · `templates/` | 화면 |

가동률은 「성공한 점검 ÷ 실제로 한 점검」 이다. 점검하지 못한 시간은 가동률에 넣지 않고 감시 공백으로 따로 보인다.
