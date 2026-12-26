import uuid
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.jobs import notify_ticket
from app.modules.auth import accounts
from app.modules.auth.deps import CurrentActor, Db
from app.modules.housing import service as housing
from app.modules.industries import service as industries
from app.modules.tickets import service
from app.modules.tickets.models import ALL_CATEGORIES, CATEGORIES, STATUSES, UNFINISHED
from app.modules.tickets.router import Photo, TicketForm, raise_ticket
from app.modules.tickets.schemas import TicketInput
from app.modules.workers import service as workers
from app.web.account import go
from app.web.render import render

router = APIRouter(include_in_schema=False)


def new_page(
    request: Request,
    session: Db,
    actor: Actor,
    kind: str,
    category: str,
    worker_id: int | None,
    data: TicketInput | None = None,
    error: AppError | None = None,
) -> Response:
    if actor.role == "worker":
        if actor.worker_id is None:
            return go("/enrol")
        worker = None
    else:
        worker = workers.get(session, actor, worker_id or 0)
    return render(
        request,
        "ticket_new.html",
        error.status if error else 200,
        kind=kind if kind in CATEGORIES else "",
        category=category if category in CATEGORIES.get(kind, ()) else "",
        all=CATEGORIES,
        worker=worker,
        v=data,
        client_key=data.client_key if data else str(uuid.uuid4()),
        error=error.code if error else "",
    )


@router.get("/tickets/new")
def new(
    request: Request,
    session: Db,
    actor: CurrentActor,
    kind: str = "",
    category: str = "",
    worker: int | None = None,
) -> Response:
    return new_page(request, session, actor, kind, category, worker)


@router.post("/tickets/new")
def create(
    request: Request,
    session: Db,
    actor: CurrentActor,
    data: TicketForm,
    photo: Photo = None,
    worker: int | None = None,
) -> Response:
    try:
        ticket = raise_ticket(session, actor, data, photo, worker)
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return new_page(request, session, actor, data.kind, data.category, worker, data, exc)
    # An area manager cannot open a private ticket, even one they raised for someone.
    hidden = ticket.private and actor.role == "area_manager"
    return go("/tickets?sent=1" if hidden else f"/tickets/{ticket.id}")


@router.get("/tickets")
def search(
    request: Request,
    session: Db,
    actor: CurrentActor,
    status: str = "",
    category: str = "",
    sent: bool = False,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> HTMLResponse:
    actor.require("worker", "area_manager", "admin", "hr", "owner")
    found, more = service.search(session, actor, status, category, page)
    staff = actor.role in ("admin", "area_manager")
    return render(
        request,
        "tickets.html",
        tickets=found,
        people=workers.get_many(session, {t.worker_id for t in found}) if staff else {},
        more=more,
        page=page,
        chosen=status,
        category=category,
        sent=sent,
        now=utcnow(),
        statuses=STATUSES,
        unfinished=UNFINISHED,
        categories=ALL_CATEGORIES,
    )


def ticket_page(
    request: Request, session: Db, actor: Actor, ticket_id: int, error: AppError | None = None
) -> HTMLResponse:
    ticket = service.get(session, actor, ticket_id)
    now = utcnow()
    staff = actor.role in ("admin", "area_manager")
    worker = workers.get_many(session, [ticket.worker_id])[ticket.worker_id] if staff else None
    handlers = service.possible_handlers(session, ticket) if staff else {}
    everyone = accounts.staff(session, "all") if actor.role == "admin" else {}
    industry = industries.names(session).get(ticket.industry_id or 0) if staff else None
    return render(
        request,
        "ticket.html",
        error.status if error else 200,
        error=error.code if error else "",
        k=ticket,
        worker=worker,
        phone=accounts.worker_phones(session, [ticket.worker_id]).get(ticket.worker_id)
        if staff
        else None,
        industry=industry,
        room=housing.place_names(session, [ticket.stay_id]).get(ticket.stay_id)
        if ticket.stay_id and (staff or actor.role == "owner")
        else None,
        photo=service.photo_url(actor, ticket, now),
        history=service.history(session, actor, ticket),
        handlers=handlers,
        holder=accounts.names(session, [ticket.assigned_to]).get(ticket.assigned_to)
        if staff and ticket.assigned_to
        else None,
        everyone={key: name for key, name in everyone.items() if key != actor.user_id},
        open=ticket.status in UNFINISHED,
        overdue=ticket.status in UNFINISHED and ticket.due_at < now,
        can_reopen=service.can_reopen(actor, ticket, now),
    )


@router.get("/tickets/{ticket_id}")
def one(request: Request, session: Db, actor: CurrentActor, ticket_id: int) -> HTMLResponse:
    return ticket_page(request, session, actor, ticket_id)


@router.post("/tickets/{ticket_id}")
def act(
    request: Request,
    session: Db,
    actor: CurrentActor,
    ticket_id: int,
    action: Annotated[str, Form()] = "",
    text: Annotated[str, Form()] = "",
    user_id: Annotated[int | None, Form()] = None,
    staff_only: Annotated[bool, Form()] = False,
) -> Response:
    now = utcnow()
    try:
        match action:
            case "take":
                service.assign(session, actor, ticket_id, None, now)
            case "assign":
                service.assign(session, actor, ticket_id, user_id, now)
            case "start":
                service.start(session, actor, ticket_id, now)
            case "resolve":
                service.resolve(session, actor, ticket_id, text, now)
                notify_ticket.send(ticket_id, "ANSWERED")
            case "share" | "unshare":
                service.share(session, actor, ticket_id, action == "share", now)
            case "private":
                service.make_private(session, actor, ticket_id, now)
                notify_ticket.send(ticket_id, "URGENT")
                if actor.role != "admin":
                    return go("/tickets?sent=1")
            case "about":
                service.set_about(session, actor, ticket_id, user_id or 0, now)
            case "comment":
                service.comment(session, actor, ticket_id, text, staff_only, now)
            case "solved":
                service.confirm_solved(session, actor, ticket_id, now)
            case "reopen":
                service.reopen(session, actor, ticket_id, text, now)
            case _:
                raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return ticket_page(request, session, actor, ticket_id, exc)
    return go(f"/tickets/{ticket_id}")


@router.get("/admin/deadlines")
def deadlines(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return render(request, "deadlines.html", hours=service.deadlines(session, actor))


@router.post("/admin/deadlines")
async def save_deadlines(request: Request, session: Db, actor: CurrentActor) -> Response:
    form = await request.form()
    hours = {
        category: int(value) if (value := str(form.get(category, ""))).isdecimal() else 0
        for category in ALL_CATEGORIES
    }
    service.set_deadlines(session, actor, hours)
    return go("/admin/deadlines")
