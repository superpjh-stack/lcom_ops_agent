# 엘컴에이전트 — 엘컴화인 MES 운영 에이전트의 전용 화면과 감시 (MES 와 별개의 앱 · 별개의 서버)
#
#   docker compose up -d --build        # 이 폴더(lcompro/)에서 — 엘컴에이전트 하나만 뜬다
#
# · 비밀(운영자 비밀번호 · 세션 비밀)과 운영계 주소는 이미지에 넣지 않는다 — 실행할 때 환경값으로 준다. `.env` 는 .dockerignore 다.
# · 기록은 /app/data 의 SQLite 파일 하나다(볼륨). 운영계의 DB 와는 아무 상관이 없다.
FROM python:3.12-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    LCOMPRO_ENV=prod \
    LCOMPRO_DB_PATH=/app/data/lcompro.db

RUN pip install --no-cache-dir uv==0.12.1

WORKDIR /app

# 의존성 층 — 소스가 바뀌어도 다시 받지 않는다
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --system --home-dir /app --shell /usr/sbin/nologin lcompro \
 && mkdir -p /app/data \
 && chmod -R a+rX /app/src \
 && chown -R lcompro /app/data
USER lcompro

EXPOSE 8060
# 감시가 15분 넘게 멈추면 /health 가 503 이다 — 컨테이너가 unhealthy 로 보인다
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
  CMD ["/app/.venv/bin/python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8060/health', timeout=4).status == 200 else 1)"]

# 워커는 하나 — 감시 스레드가 프로세스마다 뜬다(둘이 떠도 같은 5분 칸의 기록은 한 행이지만 점검 요청은 두 번 나간다)
# --proxy-headers: 앞단 프록시가 알려 주는 접속 IP 를 읽어 로그인 잠금이 IP 별로 걸리게 한다.
# 믿을 프록시의 주소는 환경값 FORWARDED_ALLOW_IPS 로만 준다(기본 127.0.0.1) — 아무나 보낸 X-Forwarded-For 를 믿으면 잠금을 속일 수 있다.
CMD ["/app/.venv/bin/uvicorn", "--factory", "lcompro.web:create_app", "--host", "0.0.0.0", "--port", "8060", "--proxy-headers"]
