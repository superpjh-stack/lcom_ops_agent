"""관측 — 운영계의 생존 · 응답 시간 · 인증서 남은 일.

운영계에는 GET /health 와 TLS 핸드셰이크만 보낸다. 응답 본문 · 헤더는 저장하지 않고
상태값(성공 여부 · HTTP 상태 · 걸린 시간 · 오류 종류)만 돌려준다. 어떤 실패도 예외로 올리지 않는다.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlsplit

USER_AGENT = "lcompro-watch/1"
MAX_BODY = 4096


def base_of(url: str) -> str:
    """브라우저 주소를 그대로 붙여도 `스킴://호스트[:포트]` 만 남긴다."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("주소는 http:// 또는 https:// 로 시작하고 호스트가 있어야 한다")
    parts.port   # 포트가 숫자가 아니거나 범위를 벗어나면 여기서 ValueError — 시작할 때 걸린다
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"


def _classify(exc: BaseException) -> str:
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(reason, ssl.SSLError):
        return "tls"
    return "connect"


def probe_health(base: str, *, timeout: float = 10.0) -> tuple[bool, int, int, str]:
    """`(up, status, ms, error)`. 200 이고 본문이 `{"ok": true}` 일 때만 up.

    `error`: "" · timeout · tls · connect · protocol(HTTP 가 아닌 답) · status(200 아님) · body(MES 의 답이 아님)."""
    request = urllib.request.Request(base + "/health", headers={"User-Agent": USER_AGENT})
    started = time.monotonic()
    status, body, error = 0, b"", ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            body = response.read(MAX_BODY)
    except urllib.error.HTTPError as exc:
        status, error = exc.code, "status"
    except (OSError, urllib.error.URLError) as exc:
        error = _classify(exc)
    except http.client.HTTPException:      # HTTP 가 아닌 답 · 중간에 끊긴 본문
        error = "protocol"
    ms = int((time.monotonic() - started) * 1000)
    if error:
        return False, status, ms, error
    if status != 200:
        return False, status, ms, "status"
    try:
        ok = json.loads(body).get("ok") is True
    except (ValueError, AttributeError):
        ok = False
    return (True, status, ms, "") if ok else (False, status, ms, "body")


def cert_days_left(not_after: str, now: datetime) -> int:
    """인증서 `notAfter`(예: `Mar  8 05:38:48 2027 GMT`)까지 남은 일수 — 내림."""
    return int((ssl.cert_time_to_seconds(not_after) - now.timestamp()) // 86400)


def probe_cert(base: str, *, timeout: float = 10.0, now: datetime | None = None) -> tuple[int | None, str]:
    """`(남은 일, 오류)`. https 가 아니면 볼 인증서가 없다 — `(None, "")`."""
    parts = urlsplit(base)
    if parts.scheme != "https":
        return None, ""
    try:
        context = ssl.create_default_context()
        with socket.create_connection((parts.hostname, parts.port or 443), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=parts.hostname) as tls:
                not_after = tls.getpeercert()["notAfter"]
    except (OSError, KeyError) as exc:
        return None, _classify(exc)
    return cert_days_left(not_after, now or datetime.now(timezone.utc)), ""


def observe(base: str, *, now: datetime | None = None, timeout: float = 10.0) -> dict:
    """점검 한 번 — 기록에 그대로 들어가는 dict 하나."""
    at = now or datetime.now(timezone.utc)
    up, status, ms, error = probe_health(base, timeout=timeout)
    cert_days, cert_error = probe_cert(base, timeout=timeout, now=at)
    return {"at": at.astimezone(timezone.utc).isoformat(timespec="seconds"), "up": up, "status": status,
            "ms": ms, "error": error, "cert_days": cert_days, "cert_error": cert_error}
