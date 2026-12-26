from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, case, false, func, select
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.housing.models import Property, Stay
from app.modules.tickets.models import UNFINISHED, Ticket, TicketDeadline, TicketEvent


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Who may see a ticket. The person it is about never does, whatever their role."""
    not_about_me = Ticket.about_user_id.is_distinct_from(actor.user_id)
    if actor.role == "admin":
        return [not_about_me]
    if actor.role == "area_manager":
        return [not_about_me, ~Ticket.private, Ticket.area_id.in_(actor.area_ids)]
    if actor.role == "hr":
        # Only about work: a room ticket is shared with the room's owner, not with the company.
        return [
            Ticket.shared.is_(True),
            ~Ticket.private,
            Ticket.kind == "WORK",
            Ticket.industry_id == actor.industry_id,
        ]
    if actor.role == "owner":
        own = (
            select(Stay.id)
            .join(Property, Property.id == Stay.property_id)
            .where(Property.owner_id == actor.user_id)
        )
        return [Ticket.shared.is_(True), ~Ticket.private, Ticket.stay_id.in_(own)]
    if actor.role == "worker" and actor.worker_id is not None:
        return [Ticket.worker_id == actor.worker_id]
    return [false()]


def get(session: Session, actor: Actor, ticket_id: int, lock: bool = False) -> Ticket | None:
    query = select(Ticket).where(Ticket.id == ticket_id, *visible(actor))
    return session.scalar(
        query.with_for_update().execution_options(populate_existing=True) if lock else query
    )


def search(
    session: Session,
    actor: Actor,
    statuses: Collection[str],
    category: str,
    newest_first: bool,
    offset: int,
    limit: int,
) -> Sequence[Ticket]:
    query = select(Ticket).where(Ticket.status.in_(statuses), *visible(actor))
    if category:
        query = query.where(Ticket.category == category)
    order = (Ticket.id.desc(),) if newest_first else (Ticket.due_at, Ticket.id)
    return session.scalars(query.order_by(*order).offset(offset).limit(limit)).all()


def count_unfinished(session: Session, actor: Actor) -> int:
    query = select(func.count(Ticket.id)).where(Ticket.status.in_(UNFINISHED), *visible(actor))
    return session.scalar(query) or 0


def unfinished(
    session: Session, actor: Actor, now: datetime
) -> list[tuple[int, int | None, int, int]]:
    """Area, industry (for problems at work only), unfinished tickets, and how many are late."""
    industry = case((Ticket.kind == "WORK", Ticket.industry_id))
    query = (
        select(Ticket.area_id, industry, func.count(), func.count().filter(Ticket.due_at <= now))
        .where(Ticket.status.in_(UNFINISHED), *visible(actor))
        .group_by(Ticket.area_id, industry)
    )
    return list(session.execute(query).tuples())


def by_client_key(session: Session, user_id: int, key: str) -> Ticket | None:
    return session.scalar(
        select(Ticket).where(Ticket.created_by == user_id, Ticket.client_key == key)
    )


def created_since(session: Session, worker_id: int, moment: datetime) -> int:
    query = select(func.count(Ticket.id)).where(
        Ticket.worker_id == worker_id, Ticket.created_at > moment
    )
    return session.scalar(query) or 0


def events(session: Session, ticket_id: int) -> Sequence[TicketEvent]:
    return session.scalars(
        select(TicketEvent).where(TicketEvent.ticket_id == ticket_id).order_by(TicketEvent.id)
    ).all()


def deadlines(session: Session) -> dict[str, TicketDeadline]:
    return {row.category: row for row in session.scalars(select(TicketDeadline))}


def lock_overdue(session: Session, now: datetime, limit: int) -> Sequence[Ticket]:
    """Skips tickets someone is changing right now; the next run picks them up."""
    return session.scalars(
        select(Ticket)
        .where(Ticket.status.in_(UNFINISHED), Ticket.due_at <= now, Ticket.escalated_at.is_(None))
        .order_by(Ticket.due_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()


def lock_resolved_before(session: Session, moment: datetime, limit: int) -> Sequence[Ticket]:
    return session.scalars(
        select(Ticket)
        .where(Ticket.status == "RESOLVED", Ticket.resolved_at <= moment)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
