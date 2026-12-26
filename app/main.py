import logging
from collections.abc import Awaitable, Callable

import redis
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from app import models  # noqa: F401  (registers every table)
from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import AppError
from app.modules.allocation.router import router as allocation_api
from app.modules.attendance.router import router as attendance_api
from app.modules.auth.deps import csrf_protect
from app.modules.auth.router import router as auth_api
from app.modules.billing.router import router as billing_api
from app.modules.dashboard.router import router as dashboard_api
from app.modules.demand.router import router as demand_api
from app.modules.gate.router import router as gate_api
from app.modules.housing.router import router as housing_api
from app.modules.imports.reading import MAX_FILE
from app.modules.insurance.router import router as insurance_api
from app.modules.payroll.router import router as payroll_api
from app.modules.schemes.router import router as schemes_api
from app.modules.tickets.router import router as tickets_api
from app.modules.workers.router import router as workers_api
from app.web import (
    account,
    admin,
    attendance,
    billing,
    compliance,
    dashboard,
    demands,
    gate,
    housing,
    imports,
    insurance,
    pages,
    payroll,
    schemes,
    skillcheck,
    tickets,
    workers,
)
from app.web.render import HERE, render

log = logging.getLogger("shramsetu")
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'; object-src 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), payment=(), usb=()",
}


MAX_BODY = MAX_FILE + 1024 * 1024


def body_too_big(request: Request) -> bool:
    """Decided from the headers, before anything is read. A body of unknown length is refused."""
    if "chunked" in request.headers.get("transfer-encoding", ""):
        return True
    length = request.headers.get("content-length", "0")
    return not length.isdecimal() or int(length) > MAX_BODY


def create_app() -> FastAPI:
    settings = get_settings()
    development = settings.app_env != "production"
    app = FastAPI(
        title="ShramSetu",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json" if development else None,
        dependencies=[Depends(csrf_protect)],
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    for router in (
        auth_api,
        attendance_api,
        workers_api,
        tickets_api,
        demand_api,
        allocation_api,
        pages.router,
        account.router,
        workers.router,
        tickets.router,
        demands.router,
        attendance.router,
        gate.router,
        gate_api,
        skillcheck.router,
        payroll.router,
        payroll_api,
        billing.router,
        billing_api,
        dashboard.router,
        dashboard_api,
        housing.router,
        housing_api,
        insurance.router,
        insurance_api,
        schemes.router,
        schemes_api,
        compliance.router,
        imports.router,
        admin.router,
    ):
        app.include_router(router)
    if settings.sample_data_enabled:
        app.include_router(account.developer)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        too_big = body_too_big(request)
        response = failure(request, 413, "file_too_big") if too_big else await call_next(request)
        for name, value in HEADERS.items():
            response.headers.setdefault(name, value)
        if not development:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if not request.url.path.startswith("/static"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def failure(request: Request, status: int, code: str) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": {"code": code}}, status_code=status)
        if code in ("login_required", "consent_required"):
            page = "/login" if code == "login_required" else "/consent"
            return RedirectResponse(page, status_code=303)
        return render(request, "error.html", status=status, code=code)

    @app.exception_handler(AppError)
    def app_error(request: Request, exc: AppError) -> Response:
        return failure(request, exc.status, exc.code)

    @app.exception_handler(HTTPException)
    def http_error(request: Request, exc: HTTPException) -> Response:
        code = "page_not_found" if exc.status_code == 404 else "request_failed"
        return failure(request, exc.status_code, code)

    @app.exception_handler(RequestValidationError)
    def bad_input(request: Request, exc: RequestValidationError) -> Response:
        return failure(request, 422, "request_failed")

    # An id or text that the database cannot hold, or a date outside the calendar. No page sends it.
    @app.exception_handler(DataError)
    @app.exception_handler(OverflowError)
    def impossible_value(request: Request, exc: Exception) -> Response:
        log.warning("refused an impossible value: %s", type(exc).__name__)
        return failure(request, 422, "request_failed")

    @app.exception_handler(Exception)
    def unexpected(request: Request, exc: Exception) -> Response:
        return failure(request, 500, "server_error")

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readyz(session: Session = Depends(get_session, scope="function")) -> JSONResponse:
        checks = {"database": True, "redis": True}
        try:
            session.execute(text("select 1"))
        except Exception:
            log.exception("database check failed")
            checks["database"] = False
        try:
            with redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2) as client:
                client.ping()
        except redis.RedisError:
            log.exception("redis check failed")
            checks["redis"] = False
        return JSONResponse(checks, status_code=200 if all(checks.values()) else 503)

    return app


app = create_app()
