from typing import Annotated

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core.clock import utcnow
from app.core.errors import AppError
from app.integrations.sms import get_sms
from app.modules.auth import privacy, service
from app.modules.auth.deps import LOGIN_COOKIE, SESSION_COOKIE, CurrentActor, Db, SignedIn
from app.modules.auth.models import REQUEST_KINDS
from app.modules.auth.router import finish_login, start_login
from app.modules.gate import service as gate
from app.modules.skillcheck import service as skillcheck
from app.modules.workers import service as workers
from app.web.render import language, render

router = APIRouter(include_in_schema=False)
developer = APIRouter(include_in_schema=False)  # mounted only with sample data


def go(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


@router.get("/login")
def login_page(request: Request) -> HTMLResponse:
    return render(request, "login.html")


@router.post("/login")
def login(request: Request, session: Db, phone: Annotated[str, Form()] = "") -> Response:
    response = go("/login/code")
    try:
        start_login(request, response, session, phone)
    except AppError as exc:
        return render(request, "login.html", exc.status, error=exc.code, phone=phone)
    return response


@router.get("/login/code")
def code_page(request: Request) -> Response:
    return render(request, "code.html") if LOGIN_COOKIE in request.cookies else go("/login")


@router.post("/login/code")
def code(request: Request, session: Db, code: Annotated[str, Form()] = "") -> Response:
    response = go("/")
    try:
        finish_login(request, response, session, code)
    except AppError as exc:
        return render(request, "code.html", exc.status, error=exc.code)
    return response


@router.post("/logout")
def logout(request: Request, session: Db, actor: SignedIn) -> Response:
    service.logout(session, actor, request.cookies[SESSION_COOKIE])
    response = go("/login")
    response.delete_cookie(SESSION_COOKIE)
    return response


@router.get("/consent")
def consent_page(request: Request, actor: SignedIn) -> Response:
    return go("/") if actor.consented else render(request, "consent.html")


@router.post("/consent")
def accept(request: Request, session: Db, actor: SignedIn) -> Response:
    privacy.accept(session, actor, language(request), utcnow())
    return go("/")


def me_page(
    request: Request, session: Db, actor: CurrentActor, status: int = 200, error: str = ""
) -> HTMLResponse:
    worker = workers.own_record(session, actor)
    return render(
        request,
        "me.html",
        status,
        error=error,
        worker=worker,
        photo=workers.photo_url(session, actor, worker, utcnow()) if worker else None,
        skill_checked=bool(worker and skillcheck.checked(session, [worker])),
        consent=privacy.consent(session, actor),
        requests=privacy.own_requests(session, actor),
        kinds=REQUEST_KINDS,
    )


@router.get("/me")
def me(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return me_page(request, session, actor)


@router.post("/me")
def ask(
    request: Request,
    session: Db,
    actor: CurrentActor,
    kind: Annotated[str, Form()] = "",
    details: Annotated[str, Form()] = "",
) -> Response:
    try:
        privacy.ask(session, actor, kind, details, utcnow())
    except AppError as exc:
        return me_page(request, session, actor, exc.status, exc.code)
    return go("/me")


@router.post("/me/withdraw")
def withdraw(session: Db, actor: CurrentActor) -> Response:
    gate.forget_own_face(session, actor)
    privacy.withdraw(session, actor, utcnow())
    response = go("/login")
    response.delete_cookie(SESSION_COOKIE)
    return response


@developer.get("/dev/sms")
def inbox(request: Request) -> HTMLResponse:
    from app.sample.data import USERS

    return render(request, "dev_sms.html", messages=get_sms().inbox(), users=USERS)
