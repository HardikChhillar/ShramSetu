from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, Request, Response
from fastapi.responses import HTMLResponse
from starlette.datastructures import FormData

from app.core.clock import utcnow
from app.core.errors import AppError
from app.modules.auth.deps import CurrentActor, Db
from app.modules.skillcheck import questions, service
from app.modules.skillcheck.questions import OPEN, choices_for
from app.web.account import go
from app.web.attendance import form_fields
from app.web.render import render

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]
Fields = Annotated[FormData, Depends(form_fields)]


def own_page(
    request: Request,
    session: Db,
    actor: CurrentActor,
    given: dict[str, str],
    error: AppError | None = None,
) -> HTMLResponse:
    response = render(
        request,
        "my_skill.html",
        error.status if error else 200,
        error=error.code if error else "",
        c=service.own(session, actor, utcnow()),
        open=OPEN,
        given=given,
    )
    # The microphone is off everywhere else. Here the worker may speak an answer.
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(self), payment=(), usb=()"
    return response


@router.get("/skill-check")
def overview(
    request: Request,
    session: Db,
    actor: CurrentActor,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> HTMLResponse:
    if actor.role == "worker":
        return own_page(request, session, actor, {})
    found, more = service.waiting(session, actor, page)
    return render(request, "skill_checks.html", found=found, more=more, page=page)


@router.post("/skill-check")
def answer(request: Request, session: Db, actor: CurrentActor, form: Fields) -> Response:
    given = {key: value for key, value in form.items() if isinstance(value, str)}
    try:
        service.send(session, actor, given, utcnow())
    except AppError as exc:
        if exc.status == 403:
            raise
        session.rollback()
        return own_page(request, session, actor, given, exc)
    return go("/skill-check")


def staff_page(
    request: Request,
    session: Db,
    actor: CurrentActor,
    check_id: int,
    error: AppError | None = None,
) -> HTMLResponse:
    found = service.get(session, actor, check_id)
    return render(
        request,
        "skill_check.html",
        error.status if error else 200,
        error=error.code if error else "",
        c=found.check,
        w=found.worker,
        choices=choices_for(found.check.skill)
        if found.check.questions == questions.VERSION
        else (),
        open=OPEN,
        verified=questions.VERIFIED,
    )


@router.get("/skill-check/{check_id}")
def one(request: Request, session: Db, actor: CurrentActor, check_id: int) -> HTMLResponse:
    return staff_page(request, session, actor, check_id)


@router.post("/skill-check/{check_id}")
def decide(
    request: Request,
    session: Db,
    actor: CurrentActor,
    check_id: int,
    action: Text = "",
    note: Text = "",
) -> Response:
    try:
        if action not in ("pass", "not_yet"):
            raise AppError("request_failed")
        service.decide(session, actor, check_id, action == "pass", note, utcnow())
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return staff_page(request, session, actor, check_id, exc)
    return go("/skill-check")
