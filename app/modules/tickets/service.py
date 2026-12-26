"""Tickets: OPEN -> ASSIGNED -> IN_PROGRESS -> RESOLVED -> CLOSED, and back to OPEN on a reopen."""

import re
import secrets
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, Forbidden, NotFound, TooMany
from app.core.files import clean_jpeg, signed_url
from app.core.i18n import translate
from app.core.permissions import Actor
from app.core.redact import remove_long_numbers
from app.integrations.sms import SmsSender
from app.integrations.storage import Storage
from app.modules.allocation import service as allocation
from app.modules.auth import accounts
from app.modules.housing import service as housing
from app.modules.tickets import repository
from app.modules.tickets.models import (
    ALL_CATEGORIES,
    CATEGORIES,
    PRIVATE_CATEGORIES,
    STATUSES,
    UNFINISHED,
    Ticket,
    TicketEvent,
)
from app.modules.tickets.schemas import EventView, TicketInput
from app.modules.workers import service as workers

PAGE = 50
OUTSIDE = ("hr", "owner")  # they see a ticket only after our staff share it
REOPEN_WITHIN = timedelta(days=7)
PER_WORKER_DAY = 10
MAX_TEXT = 2000


def _event(
    session: Session,
    ticket: Ticket,
    kind: str,
    now: datetime,
    actor: Actor | None = None,
    text: str = "",
    for_worker: bool = True,
) -> None:
    session.add(
        TicketEvent(
            ticket_id=ticket.id,
            at=now,
            actor_user_id=actor.user_id if actor else None,
            kind=kind,
            text=text,
            for_worker=for_worker,
        )
    )


def _text(value: str, needed: str = "") -> str:
    """Tidy free text; `needed` is the error code when it may not be empty."""
    value = remove_long_numbers(value.strip()[:MAX_TEXT])
    if needed and not value:
        raise AppError(needed)
    return value


def _due(session: Session, ticket: Ticket, now: datetime) -> datetime:
    """Private tickets are never slower than a harassment ticket."""
    rows = repository.deadlines(session)
    hours = rows[ticket.category].hours
    if ticket.private:
        hours = min(hours, rows["HARASSMENT"].hours)
    return now + timedelta(hours=hours)


# --- raising


def create(
    session: Session,
    actor: Actor,
    data: TicketInput,
    photo: bytes | None,
    storage: Storage,
    now: datetime,
    worker_id: int | None = None,
) -> tuple[Ticket, bool]:
    """Raise a ticket for oneself, or as staff for a worker of one's area.

    Returns the ticket and whether it is new: sending the same `client_key` again finds the first.
    """
    if actor.role == "worker":
        worker = workers.own_record(session, actor)
        if worker is None:
            raise Forbidden("enrol_first")
    else:
        worker = workers.get(session, actor, worker_id or 0)
    if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", data.client_key):
        raise AppError("request_failed")
    earlier = repository.by_client_key(session, actor.user_id, data.client_key)
    if earlier is not None:
        return earlier, False
    if data.category not in CATEGORIES.get(data.kind, ()):
        raise AppError("category_needed")
    details = _text(data.details)
    if data.category == "OTHER" and not details and not photo:
        raise AppError("ticket_empty")
    if repository.created_since(session, worker.id, now - timedelta(days=1)) >= PER_WORKER_DAY:
        raise TooMany("ticket_limit")
    ticket = Ticket(
        area_id=worker.area_id,
        worker_id=worker.id,
        industry_id=allocation.current_industry(session, worker.id, ist_date(now)),
        stay_id=housing.current_stay(session, worker.id) if data.kind == "STAY" else None,
        created_by=actor.user_id,
        client_key=data.client_key,
        kind=data.kind,
        category=data.category,
        details=details,
        private=data.about_staff or data.category in PRIVATE_CATEGORIES,
        created_at=now,
    )
    ticket.due_at = _due(session, ticket, now)
    if photo:
        content = clean_jpeg(photo)
        ticket.photo_key = f"tickets/{secrets.token_hex(16)}.jpg"
        storage.save(ticket.photo_key, content)
    session.add(ticket)
    try:
        session.flush()
        _event(session, ticket, "CREATED", now, actor)
        session.commit()
    except IntegrityError:  # the same ticket arrived twice at the same moment
        session.rollback()
        if ticket.photo_key:
            storage.delete(ticket.photo_key)
        earlier = repository.by_client_key(session, actor.user_id, data.client_key)
        if earlier is None:
            raise
        return earlier, False
    return ticket, True


# --- reading


def search(
    session: Session, actor: Actor, status: str = "", category: str = "", page: int = 1
) -> tuple[Sequence[Ticket], bool]:
    """Unfinished tickets by deadline, unless a status is asked for. Workers see all their own."""
    statuses: tuple[str, ...] = (status,) if status in STATUSES else UNFINISHED
    if actor.role == "worker":
        statuses = STATUSES
    category = category if category in ALL_CATEGORIES else ""
    newest_first = actor.role == "worker" or status in ("RESOLVED", "CLOSED")
    offset = (page - 1) * PAGE
    found = repository.search(session, actor, statuses, category, newest_first, offset, PAGE + 1)
    return found[:PAGE], len(found) > PAGE


def count_unfinished(session: Session, actor: Actor) -> int:
    return repository.count_unfinished(session, actor)


def unfinished(
    session: Session, actor: Actor, now: datetime
) -> list[tuple[int, int | None, int, int]]:
    """Area, industry (for problems at work only), unfinished tickets, and how many are late."""
    return repository.unfinished(session, actor, now)


def get(session: Session, actor: Actor, ticket_id: int, lock: bool = False) -> Ticket:
    ticket = repository.get(session, actor, ticket_id, lock)
    if ticket is None:
        raise NotFound("ticket_not_found")
    return ticket


def photo_url(actor: Actor, ticket: Ticket, now: datetime) -> str | None:
    """Call with a ticket returned by `get`, which checks access. HR and owners never see the
    photo: it may show who complained."""
    if ticket.photo_key is None or actor.role in OUTSIDE:
        return None
    return signed_url(actor, ticket.photo_key, now)


def history(session: Session, actor: Actor, ticket: Ticket) -> list[EventView]:
    """What this person may read. Workers see no staff names; HR and owners see only their own
    replies."""
    events = repository.events(session, ticket.id)
    if actor.role == "worker":
        events = [e for e in events if e.for_worker]
    elif actor.role in OUTSIDE:
        events = [e for e in events if e.actor_user_id == actor.user_id]
    names = accounts.names(session, {e.actor_user_id for e in events if e.actor_user_id})
    hide = actor.role == "worker"
    return [
        EventView(
            at=e.at,
            who=None
            if e.actor_user_id is None or (hide and e.actor_user_id != actor.user_id)
            else names[e.actor_user_id],
            kind=e.kind,
            text=e.text,
            for_worker=e.for_worker,
        )
        for e in events
    ]


def possible_handlers(session: Session, ticket: Ticket) -> dict[int, str]:
    staff = accounts.staff(session, None if ticket.private else ticket.area_id)
    return {user_id: name for user_id, name in staff.items() if user_id != ticket.about_user_id}


def can_reopen(actor: Actor, ticket: Ticket, now: datetime) -> bool:
    return (
        actor.role == "worker"
        and ticket.status in ("RESOLVED", "CLOSED")
        and ticket.resolved_at is not None
        and now <= ticket.resolved_at + REOPEN_WITHIN
    )


# --- staff actions


def _staff(session: Session, actor: Actor, ticket_id: int) -> Ticket:
    actor.require("admin", "area_manager")
    return get(session, actor, ticket_id, lock=True)


def _unfinished(ticket: Ticket) -> None:
    if ticket.status not in UNFINISHED:
        raise Conflict("ticket_moved_on")


def _mine(actor: Actor, ticket: Ticket) -> None:
    if ticket.assigned_to != actor.user_id:
        raise Conflict("ticket_not_yours")


def assign(
    session: Session, actor: Actor, ticket_id: int, to_user_id: int | None, now: datetime
) -> None:
    """Take a ticket, or as admin give it to someone who is allowed to see it."""
    ticket = _staff(session, actor, ticket_id)
    _unfinished(ticket)
    target = to_user_id or actor.user_id
    if actor.role != "admin" and (
        target != actor.user_id or ticket.assigned_to not in (None, actor.user_id)
    ):
        raise Forbidden("not_allowed")
    handlers = possible_handlers(session, ticket)
    if target not in handlers:
        raise AppError("handler_invalid")
    if ticket.assigned_to == target:
        return  # a repeated tap changes nothing
    ticket.assigned_to, ticket.status = target, "ASSIGNED"
    _event(session, ticket, "ASSIGNED", now, actor, handlers[target], for_worker=False)
    session.commit()


def start(session: Session, actor: Actor, ticket_id: int, now: datetime) -> None:
    ticket = _staff(session, actor, ticket_id)
    _mine(actor, ticket)
    if ticket.status != "ASSIGNED":
        raise Conflict("ticket_moved_on")
    ticket.status = "IN_PROGRESS"
    _event(session, ticket, "STARTED", now, actor)
    session.commit()


def resolve(session: Session, actor: Actor, ticket_id: int, text: str, now: datetime) -> None:
    ticket = _staff(session, actor, ticket_id)
    _mine(actor, ticket)
    if ticket.status != "IN_PROGRESS":
        raise Conflict("ticket_moved_on")
    text = _text(text, "resolution_needed")
    ticket.status, ticket.resolved_at = "RESOLVED", now
    _event(session, ticket, "RESOLVED", now, actor, text)
    session.commit()


def share(session: Session, actor: Actor, ticket_id: int, shared: bool, now: datetime) -> None:
    """Let the industry's HR, or for a room its owner, see the problem, without the worker's name
    or photo."""
    ticket = _staff(session, actor, ticket_id)
    if shared:
        _unfinished(ticket)
        other_side = ticket.industry_id if ticket.kind == "WORK" else ticket.stay_id
        if ticket.private or other_side is None:
            raise Conflict("cannot_share")
    if ticket.shared != shared:
        ticket.shared = shared
        _event(session, ticket, "SHARED" if shared else "UNSHARED", now, actor, for_worker=False)
    session.commit()


def make_private(session: Session, actor: Actor, ticket_id: int, now: datetime) -> None:
    """Hand a sensitive ticket to the admins. An area manager loses sight of it."""
    ticket = _staff(session, actor, ticket_id)
    _unfinished(ticket)
    if ticket.private:
        return
    ticket.private, ticket.shared = True, False
    ticket.assigned_to, ticket.status = None, "OPEN"
    ticket.due_at = min(ticket.due_at, _due(session, ticket, now))
    _event(session, ticket, "PRIVATE", now, actor, for_worker=False)
    session.commit()


def set_about(session: Session, actor: Actor, ticket_id: int, about: int, now: datetime) -> None:
    """Record which staff member a private ticket is about. They can no longer open it."""
    actor.require("admin")
    ticket = get(session, actor, ticket_id, lock=True)
    if not ticket.private or about == actor.user_id or about not in accounts.staff(session, "all"):
        raise Conflict("about_invalid")
    ticket.about_user_id = about
    if ticket.assigned_to == about:
        _unfinished(ticket)
        ticket.assigned_to, ticket.status = None, "OPEN"
    _event(session, ticket, "ABOUT", now, actor, for_worker=False)
    session.commit()


# --- everyone who can see the ticket


def comment(
    session: Session, actor: Actor, ticket_id: int, text: str, staff_only: bool, now: datetime
) -> None:
    ticket = get(session, actor, ticket_id, lock=True)
    _unfinished(ticket)
    # The worker should not learn from the reply that HR or the owner was told, unless we say so.
    for_worker = actor.role == "worker" or (actor.role not in OUTSIDE and not staff_only)
    _event(session, ticket, "COMMENT", now, actor, _text(text, "comment_needed"), for_worker)
    session.commit()


def confirm_solved(session: Session, actor: Actor, ticket_id: int, now: datetime) -> None:
    actor.require("worker")
    ticket = get(session, actor, ticket_id, lock=True)
    if ticket.status != "RESOLVED":
        raise Conflict("ticket_moved_on")
    ticket.status = "CLOSED"
    _event(session, ticket, "CLOSED", now, actor)
    session.commit()


def reopen(session: Session, actor: Actor, ticket_id: int, text: str, now: datetime) -> None:
    """Within 7 days of the answer. The deadline starts again and nobody holds the ticket."""
    actor.require("worker")
    ticket = get(session, actor, ticket_id, lock=True)
    if not can_reopen(actor, ticket, now):
        raise Conflict("reopen_too_late")
    ticket.status, ticket.assigned_to, ticket.shared = "OPEN", None, False
    ticket.resolved_at = ticket.escalated_at = None
    ticket.reopened += 1
    ticket.due_at = _due(session, ticket, now)
    _event(session, ticket, "REOPENED", now, actor, _text(text))
    session.commit()


# --- scheduled work


def escalate_overdue(session: Session, now: datetime, limit: int = 200) -> list[int]:
    """Mark tickets that passed their deadline; returns their ids so that admins are told."""
    tickets = repository.lock_overdue(session, now, limit)
    for ticket in tickets:
        ticket.escalated_at = now
        _event(session, ticket, "ESCALATED", now)
    session.commit()
    return [ticket.id for ticket in tickets]


def close_old(session: Session, now: datetime, limit: int = 200) -> int:
    """Close answered tickets once the time to reopen has passed."""
    tickets = repository.lock_resolved_before(session, now - REOPEN_WITHIN, limit)
    for ticket in tickets:
        ticket.status = "CLOSED"
        _event(session, ticket, "CLOSED", now)
    session.commit()
    return len(tickets)


def notify(session: Session, ticket_id: int, about: str, sms: SmsSender) -> None:
    """SMS with the ticket number only. The subject never leaves the app."""
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        return
    if about == "ANSWERED":
        phones = list(accounts.worker_phones(session, [ticket.worker_id]).values())
        languages: tuple[str, ...] = ("hi", "en")
    else:
        phones = accounts.admin_phones(session, except_user=ticket.about_user_id)
        languages = ("en",)
    text = " ".join(translate(lang, f"sms.{about}") for lang in languages)
    for phone in phones:
        sms.send(phone, f"{text} #{ticket.id}")


# --- deadlines


def deadlines(session: Session, actor: Actor) -> dict[str, int]:
    actor.require("admin")
    rows = repository.deadlines(session)
    return {category: rows[category].hours for category in ALL_CATEGORIES}


def set_deadlines(session: Session, actor: Actor, hours: Mapping[str, int]) -> None:
    actor.require("admin")
    if set(hours) != set(ALL_CATEGORIES) or not all(1 <= h <= 720 for h in hours.values()):
        raise AppError("hours_invalid")
    for category, row in repository.deadlines(session).items():
        row.hours = hours[category]
    session.commit()
