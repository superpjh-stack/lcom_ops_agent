"""설정 — `LCOMPRO_*` 환경값만 읽는다. 기본 비밀번호 · 기본 세션 비밀은 없다.

빠지거나 틀린 것이 있으면 이름을 전부 모아 한 번에 말하고 뜨지 않는다. 값은 메시지에 싣지 않는다.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import probe

PREFIX = "LCOMPRO_"
MIN_PASSWORD = 12          # prod — 서버에 올릴 때
MIN_PASSWORD_DEV = 10      # dev — 내 PC 에서 띄워 볼 때만
MIN_SECRET = 32


class SettingsError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    target_base: str        # 운영계 — `스킴://호스트[:포트]`
    admin_user: str
    admin_password: str
    session_secret: str
    db_path: Path
    env: str                # dev | prod
    watch: bool
    ai: bool = False        # AI 분석 — 기본은 꺼짐
    ai_model: str = "claude-opus-5-6"
    knowledge_dir: Path | None = None   # 비면 꾸러미 안의 지식 폴더


def load(environ: Mapping[str, str] = os.environ) -> Settings:
    def get(name: str, default: str = "") -> str:
        return (environ.get(PREFIX + name) or default).strip()

    problems: list[str] = []
    target = ""
    try:
        target = probe.base_of(get("TARGET_URL"))
    except ValueError:
        problems.append(f"{PREFIX}TARGET_URL — 운영계 주소(http:// 또는 https:// 로 시작)가 필요하다")
    env = get("ENV", "dev")
    password = get("ADMIN_PASSWORD")
    min_password = MIN_PASSWORD_DEV if env == "dev" else MIN_PASSWORD
    if len(password) < min_password:
        problems.append(f"{PREFIX}ADMIN_PASSWORD — {min_password}자 이상이어야 한다")
    secret = get("SESSION_SECRET")
    if len(secret) < MIN_SECRET:
        problems.append(f"{PREFIX}SESSION_SECRET — {MIN_SECRET}자 이상이어야 한다")
    if env not in ("dev", "prod"):
        problems.append(f"{PREFIX}ENV — dev 또는 prod 여야 한다")
    ai = get("AI", "0")
    if ai not in ("0", "1"):
        problems.append(f"{PREFIX}AI — 0(꺼짐) 또는 1(켜짐) 이어야 한다")
    if problems:
        raise SettingsError("엘컴에이전트 설정이 빠졌거나 맞지 않아 시작하지 않는다:\n  - " + "\n  - ".join(problems))
    return Settings(target_base=target, admin_user=get("ADMIN_USER", "operator"), admin_password=password,
                    session_secret=secret, db_path=Path(get("DB_PATH", "data/lcompro.db")), env=env,
                    watch=get("WATCH", "1") != "0", ai=ai == "1",
                    ai_model=get("AI_MODEL", "claude-opus-5-6"),
                    knowledge_dir=Path(get("KNOWLEDGE_DIR")) if get("KNOWLEDGE_DIR") else None)
