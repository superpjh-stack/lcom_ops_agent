"""엘컴프로 웹 — 로그인 · 화면 · /health. 감시 스레드도 이 프로그램 안에서 돈다.

인증 없이 열리는 것은 /health · /login · /static 뿐이다.
"""
from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import rules, settings, views
from .settings import Settings
from .store import Store, iso
from .watch import Watcher

HERE = Path(__file__).parent
SESSION_HOURS = 8
LOCK_FAILURES = 5
LOCK_WINDOW = timedelta(minutes=15)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Content-Security-Policy": ("default-src 'self'; object-src 'none'; base-uri 'none'; "
                                "frame-ancestors 'none'; form-action 'self'"),
}

templates = Jinja2Templates(directory=HERE / "templates")


class NotLoggedIn(Exception):
    pass


def require_login(request: Request) -> str:
    user = request.session.get("user")
    if not user:
        raise NotLoggedIn
    return user


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def create_app(cfg: Settings | None = None) -> FastAPI:
    cfg = cfg or settings.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        watcher = None
        if cfg.watch:
            watcher = Watcher(cfg.target_base, app.state.store)
            watcher.start()
        yield
        if watcher:
            watcher.stop()

    app = FastAPI(title="엘컴프로", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.cfg = cfg
    app.state.store = Store(cfg.db_path)
    app.state.started_at = datetime.now(timezone.utc)
    app.state.clock = lambda: datetime.now(timezone.utc)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    app.add_middleware(SessionMiddleware, secret_key=cfg.session_secret, session_cookie="lcompro_session",
                       same_site="lax", max_age=SESSION_HOURS * 3600, https_only=cfg.env == "prod")
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.exception_handler(NotLoggedIn)
    async def to_login(request: Request, exc: NotLoggedIn):
        return RedirectResponse("/login", status_code=303)

    def page(request: Request, name: str, ctx: dict | None = None, status_code: int = 200):
        base = {"user": request.session.get("user"), "current": name.removesuffix(".html")}
        return templates.TemplateResponse(request, name, {**base, **(ctx or {})}, status_code=status_code)

    # ── /health (인증 없이 열린다 — 상태값만 싣는다. 대상 주소 · 버전은 싣지 않는다) ──
    @app.get("/health")
    def health(request: Request) -> JSONResponse:
        if not cfg.watch:
            return JSONResponse({"ok": True, "watch": "꺼짐"})
        last = app.state.store.last_check()
        fresh = app.state.started_at                    # 막 떴을 때는 첫 점검을 기다려 준다
        if last:
            fresh = max(fresh, datetime.fromisoformat(last["at"]))
        ok = (app.state.clock() - fresh).total_seconds() <= rules.STALE_S
        return JSONResponse({"ok": ok, "watch": "정상" if ok else "멈춤"}, status_code=200 if ok else 503)

    # ── 로그인 ──
    @app.get("/login")
    def login_form(request: Request):
        if request.session.get("user"):
            return RedirectResponse("/", status_code=303)
        return page(request, "login.html")

    @app.post("/login")
    async def login(request: Request):
        form = await request.form()
        username, password = str(form.get("username", "")), str(form.get("password", ""))
        store: Store = app.state.store
        now = app.state.clock()
        ip = request.client.host if request.client else "unknown"
        if store.failed_logins_since(ip, now - LOCK_WINDOW) >= LOCK_FAILURES:
            store.add_login(iso(now), ip, False)        # 잠긴 동안의 시도도 실패로 센다
            return page(request, "login.html", {"error": "시도가 너무 많습니다. 잠시 뒤 다시 시도하세요."}, 429)
        ok = _same(username, cfg.admin_user) & _same(password, cfg.admin_password)   # 둘 다 끝까지 비교한다
        store.add_login(iso(now), ip, ok)
        if not ok:
            return page(request, "login.html", {"error": "아이디 또는 비밀번호가 맞지 않습니다."}, 401)
        request.session.clear()
        request.session["user"] = cfg.admin_user
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # ── 화면 ──
    @app.get("/")
    def status(request: Request, user: str = Depends(require_login)):
        return page(request, "status.html", views.status_view(app.state.store, app.state.clock()))

    @app.get("/incidents")
    def incidents(request: Request, user: str = Depends(require_login)):
        return page(request, "incidents.html", views.incidents_view(app.state.store, app.state.clock()))

    @app.get("/reports/{day}")
    def report(request: Request, day: str, user: str = Depends(require_login)):
        ctx = views.report_view(app.state.store, day, app.state.clock())
        if ctx is None:
            return page(request, "notfound.html", status_code=404)
        return page(request, "report.html", ctx)

    return app
