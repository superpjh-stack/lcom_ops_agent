"""엘컴에이전트 웹 — 로그인 · 화면 · /health. 감시 스레드도 이 프로그램 안에서 돈다.

인증 없이 열리는 것은 /health · /login · /static 뿐이다.
"""
from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import access, agent, flow, rules, settings, views
from .knowledge import DEFAULT_ROOT, Knowledge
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


class BadInput(Exception):
    """사람이 넣은 값이 틀렸다 — 422 와 읽을 문장."""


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
            worker = agent.Worker(app.state.store, knowledge=app.state.knowledge, ai=app.state.ai)
            app.state.worker = worker

            def alarm(events: list[dict]) -> None:       # 감시가 낸 사고 → 장애 건 → 에이전트를 깨운다
                agent.on_events(app.state.store, events)
                agent.reconcile(app.state.store)         # 점검 때마다 — 건 없이 열려 있는 사고를 메운다
                worker.kick()

            watcher = Watcher(cfg.target_base, app.state.store, on_events=alarm)
            agent.reconcile(app.state.store)             # 지난 실행이 건을 만들기 전에 꺼졌을 수 있다
            worker.start()                               # 뜨자마자 한 바퀴 — 꺼지기 전에 남은 건을 이어받는다
            watcher.start()
        yield
        if watcher:
            watcher.stop()
            app.state.worker.stop()
            app.state.worker = None

    app = FastAPI(title="엘컴에이전트", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.cfg = cfg
    app.state.store = Store(cfg.db_path)
    app.state.started_at = datetime.now(timezone.utc)
    app.state.clock = lambda: datetime.now(timezone.utc)
    app.state.knowledge = Knowledge(cfg.knowledge_dir or DEFAULT_ROOT)
    app.state.ai = None
    app.state.worker = None
    if cfg.ai:
        from . import llm
        try:
            app.state.ai = llm.Ai(model=cfg.ai_model)
        except llm.AiError as exc:                       # 켰는데 쓸 수 없으면 조용히 끄지 않고 뜨지 않는다
            raise settings.SettingsError(f"LCOMPRO_AI=1 이지만 AI 를 쓸 수 없다 — {exc}") from exc

    async def kick() -> None:
        """에이전트를 깨운다. 일꾼 스레드가 없으면(감시 꺼짐) 이 요청 안에서 남은 턴을 돈다 — 다른 요청은 막지 않는다."""
        if app.state.worker:
            app.state.worker.kick()
        else:
            await run_in_threadpool(agent.run_ready, app.state.store, knowledge=app.state.knowledge,
                                    ai=app.state.ai, now=app.state.clock)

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
    def snapshot(now: datetime):
        return access.read_snapshot(cfg.db_path.with_name("mes-access.json"), now)

    @app.get("/access")
    def access_status(request: Request, user: str = Depends(require_login)):
        now = app.state.clock()
        return page(request, "access.html", {"mes": snapshot(now), "checked": views.hm(now),
                                            "local": app.state.store.login_summary(now)})

    @app.get("/")
    def status(request: Request, user: str = Depends(require_login)):
        now = app.state.clock()
        return page(request, "status.html", {**views.status_view(app.state.store, now), "mes": snapshot(now)})

    @app.get("/incidents")
    def incidents(request: Request, user: str = Depends(require_login)):
        return page(request, "incidents.html", views.incidents_view(app.state.store, app.state.clock()))

    @app.get("/reports/{day}")
    def report(request: Request, day: str, user: str = Depends(require_login)):
        ctx = views.report_view(app.state.store, day, app.state.clock())
        if ctx is None:
            return page(request, "notfound.html", status_code=404)
        return page(request, "report.html", ctx)

    # ── 관제 · 요청 ──
    def ai_flags() -> dict:                              # 켜져 있다 = 실제로 부를 수 있는 연결이 있다
        return {"ai_on": app.state.ai is not None, "ai_model": cfg.ai_model}

    @app.get("/control")
    def control(request: Request, user: str = Depends(require_login)):
        return page(request, "control.html", views.control_view(app.state.store, app.state.clock(), **ai_flags()))

    @app.get("/requests")
    def requests(request: Request, user: str = Depends(require_login)):
        return page(request, "requests.html", views.requests_view(app.state.store, app.state.clock(), **ai_flags()))

    @app.post("/requests")
    async def new_request(request: Request, user: str = Depends(require_login)):
        form = await request.form()
        title, body, kind = (str(form.get(name, "")).strip() for name in ("title", "body", "kind"))
        error = ""
        if not title:
            error = "제목을 적는다."
        elif len(title) > views.TITLE_MAX:
            error = f"제목은 {views.TITLE_MAX}자까지다."
        elif len(body) > views.BODY_MAX:
            error = f"내용은 {views.BODY_MAX}자까지다."
        elif kind and kind not in flow.REQUEST_KINDS:
            error = "유형은 목록에서 고른다."
        if error:
            ctx = views.requests_view(app.state.store, app.state.clock(), **ai_flags(), error=error,
                                      form={"title": title, "body": body, "kind": kind})
            return page(request, "requests.html", ctx, 422)
        ticket = agent.open_request(app.state.store, title=title, body=body, kind=kind, requester=user,
                                    now=app.state.clock())
        await kick()
        return RedirectResponse(f"/requests/{ticket['key']}", status_code=303)

    def detail(request: Request, key: str, *, error: str = "", status_code: int = 200):
        ctx = views.request_view(app.state.store, key, app.state.clock(), error=error,
                                 ai_on=ai_flags()["ai_on"])
        if ctx is None:
            return page(request, "notfound.html", status_code=404)
        return page(request, "request.html", ctx, status_code)

    @app.get("/requests/{key}")
    def request_detail(request: Request, key: str, user: str = Depends(require_login)):
        return detail(request, key)

    async def decide(request: Request, key: str, act) -> RedirectResponse:
        """사람의 결정 하나 — 값이 틀리면 422, 지금 단계에서 할 수 없으면 409. 둘 다 이유를 문장으로 준다."""
        if app.state.store.ticket(key) is None:
            return page(request, "notfound.html", status_code=404)
        form = await request.form()
        try:
            act({name: str(value).strip() for name, value in form.items()})
        except BadInput as exc:
            return detail(request, key, error=str(exc), status_code=422)
        except flow.NotAllowed as exc:
            return detail(request, key, error=str(exc), status_code=409)
        await kick()
        return RedirectResponse(f"/requests/{key}", status_code=303)

    def note_of(form: dict) -> str:
        note = form.get("note", "")
        if len(note) > views.NOTE_MAX:                   # 잘라서 받지 않는다 — 적은 사람이 줄인다
            raise BadInput(f"메모는 {views.NOTE_MAX}자까지다. 지금 {len(note)}자다.")
        return note

    @app.post("/requests/{key}/intent")
    async def intent(request: Request, key: str, user: str = Depends(require_login)):
        def act(form: dict) -> None:
            if form.get("decision") not in ("approve", "reject"):
                raise flow.NotAllowed("승인 또는 반려를 고른다")
            agent.decide_intent(app.state.store, key, approve=form["decision"] == "approve",
                                kind=form.get("kind") or None, note=note_of(form), by=user, now=app.state.clock())
        return await decide(request, key, act)

    @app.post("/requests/{key}/close")
    async def close(request: Request, key: str, user: str = Depends(require_login)):
        def act(form: dict) -> None:
            agent.close(app.state.store, key, outcome=form.get("outcome", ""), note=note_of(form),
                        by=user, now=app.state.clock())
        return await decide(request, key, act)

    @app.post("/requests/{key}/tasks")
    async def task(request: Request, key: str, user: str = Depends(require_login)):
        def act(form: dict) -> None:
            state = form.get("state", "")
            if state not in flow.TASK_STATES:
                raise BadInput(f"절차는 {' 또는 '.join(flow.TASK_STATES)} 중 하나로 표시한다.")
            note = note_of(form)
            if state == flow.SKIPPED and not note:
                raise BadInput("건너뛰면 사유를 적는다.")
            agent.check_task(app.state.store, key, task=form.get("task", ""), state=state, note=note,
                             by=user, now=app.state.clock())
        return await decide(request, key, act)

    @app.post("/requests/{key}/retry")
    async def retry(request: Request, key: str, user: str = Depends(require_login)):
        return await decide(request, key, lambda form: agent.retry(app.state.store, key, by=user, now=app.state.clock()))

    return app
