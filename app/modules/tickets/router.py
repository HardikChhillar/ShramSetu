from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile

from app.core.clock import utcnow
from app.core.files import MAX_PHOTO
from app.core.permissions import Actor
from app.integrations.storage import get_storage
from app.jobs import notify_ticket
from app.modules.auth.deps import CurrentActor, Db
from app.modules.tickets import service
from app.modules.tickets.models import Ticket
from app.modules.tickets.schemas import Created, TicketInput, TicketSummary

router = APIRouter(prefix="/api/v1/tickets", tags=["tickets"])
Photo = Annotated[UploadFile | None, File()]


def ticket_form(
    kind: Annotated[str, Form()] = "",
    category: Annotated[str, Form()] = "",
    details: Annotated[str, Form()] = "",
    about_staff: Annotated[bool, Form()] = False,
    client_key: Annotated[str, Form()] = "",
) -> TicketInput:
    return TicketInput(
        kind=kind,
        category=category,
        details=details,
        about_staff=about_staff,
        client_key=client_key,
    )


TicketForm = Annotated[TicketInput, Depends(ticket_form)]


def raise_ticket(
    session: Db,
    actor: Actor,
    data: TicketInput,
    photo: UploadFile | None,
    worker_id: int | None = None,
) -> Ticket:
    content = photo.file.read(MAX_PHOTO + 1) if photo else None
    ticket, new = service.create(
        session, actor, data, content or None, get_storage(), utcnow(), worker_id
    )
    if new and ticket.private:
        notify_ticket.send(ticket.id, "URGENT")
    return ticket


@router.post("", status_code=201)
def create(session: Db, actor: CurrentActor, data: TicketForm, photo: Photo = None) -> Created:
    actor.require("worker")
    return Created(id=raise_ticket(session, actor, data, photo).id)


@router.get("")
def search(
    session: Db,
    actor: CurrentActor,
    status: str = "",
    category: str = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> list[TicketSummary]:
    found, _ = service.search(session, actor, status, category, page)
    return [TicketSummary.model_validate(ticket) for ticket in found]


@router.get("/{ticket_id}")
def one(session: Db, actor: CurrentActor, ticket_id: int) -> TicketSummary:
    return TicketSummary.model_validate(service.get(session, actor, ticket_id))
