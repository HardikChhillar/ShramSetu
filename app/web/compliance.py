from typing import Annotated

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.modules.allocation import compliance
from app.modules.allocation import service as allocation
from app.modules.allocation.models import LIMIT_KINDS, RATE_KINDS, TAX_KINDS, WAGE_CLASSES
from app.modules.auth.admin import STATES
from app.modules.auth.deps import CurrentActor, Db
from app.modules.workers import service as workers
from app.modules.workers.rules import parse_date
from app.web.account import go
from app.web.demands import number
from app.web.render import render

router = APIRouter(prefix="/admin", include_in_schema=False)
Text = Annotated[str, Form()]


def overview_page(
    request: Request, session: Db, actor: Actor, error: AppError | None = None
) -> HTMLResponse:
    today = ist_date(utcnow())
    data = compliance.overview(session, actor, today)
    return render(
        request,
        "compliance.html",
        error.status if error else 200,
        error=error.code if error else "",
        o=data,
        people=workers.get_many(session, [a.worker_id for a in data.underpaid]),
        states=STATES,
        today=today,
    )


@router.get("/compliance")
def overview(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return overview_page(request, session, actor)


@router.post("/compliance")
def add_licence(
    request: Request,
    session: Db,
    actor: CurrentActor,
    state: Text = "",
    number_text: Annotated[str, Form(alias="number")] = "",
    worker_limit: Text = "",
    valid_from: Text = "",
    valid_to: Text = "",
) -> Response:
    try:
        compliance.add_licence(
            session,
            actor,
            state,
            number_text,
            number(worker_limit),
            parse_date(valid_from),
            parse_date(valid_to),
        )
    except AppError as exc:
        if exc.status == 403:
            raise
        return overview_page(request, session, actor, exc)
    return go("/admin/compliance")


@router.post("/compliance/raise")
def raise_all(request: Request, session: Db, actor: CurrentActor) -> Response:
    try:
        allocation.raise_to_minimum(session, actor, utcnow())
    except AppError as exc:
        if exc.status == 403:
            raise
        session.rollback()
        return overview_page(request, session, actor, exc)
    return go("/admin/compliance")


@router.post("/compliance/licences/{licence_id}/retire")
def retire(session: Db, actor: CurrentActor, licence_id: int) -> Response:
    compliance.retire_licence(session, actor, licence_id)
    return go("/admin/compliance")


def wages_page(
    request: Request, session: Db, actor: Actor, error: AppError | None = None
) -> HTMLResponse:
    wages, limits, rates = compliance.figures(session, actor)
    return render(
        request,
        "wages.html",
        error.status if error else 200,
        error=error.code if error else "",
        wages=wages,
        limits=limits,
        rates=rates,
        rate_kinds=RATE_KINDS + TAX_KINDS,
        classes=WAGE_CLASSES,
        kinds=LIMIT_KINDS,
        states=STATES,
    )


@router.get("/wages")
def wages(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return wages_page(request, session, actor)


@router.post("/wages")
def add_figure(
    request: Request,
    session: Db,
    actor: CurrentActor,
    kind: Text = "",
    state: Text = "",
    monthly: Text = "",
    effective_from: Text = "",
    source_url: Text = "",
) -> Response:
    try:
        compliance.add_figure(
            session,
            actor,
            kind,
            state,
            compliance.money(monthly),
            parse_date(effective_from),
            source_url,
        )
    except AppError as exc:
        if exc.status == 403:
            raise
        return wages_page(request, session, actor, exc)
    return go("/admin/wages")


@router.post("/wages/{table}/{row_id}")
def change_figure(
    request: Request, session: Db, actor: CurrentActor, table: str, row_id: int, action: Text = ""
) -> Response:
    try:
        if action == "verify":
            compliance.verify_figure(session, actor, table, row_id, utcnow())
        elif action == "remove":
            compliance.remove_figure(session, actor, table, row_id)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return wages_page(request, session, actor, exc)
    return go("/admin/wages")
