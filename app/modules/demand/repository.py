from collections.abc import Collection, Sequence

from sqlalchemy import ColumnElement, false, func, select
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.demand.models import FILLING, UNFINISHED, Demand, DemandLine


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [Demand.area_id.in_(actor.area_ids)]
    if actor.role == "hr":
        return [Demand.industry_id == actor.industry_id]
    return [false()]


def get(session: Session, actor: Actor, demand_id: int, lock: bool = False) -> Demand | None:
    query = select(Demand).where(Demand.id == demand_id, *visible(actor))
    return session.scalar(
        query.with_for_update().execution_options(populate_existing=True) if lock else query
    )


def lock_any(session: Session, demand_id: int) -> Demand | None:
    return session.get(Demand, demand_id, with_for_update=True, populate_existing=True)


def line(session: Session, line_id: int, fresh: bool = False) -> DemandLine | None:
    return session.get(DemandLine, line_id, populate_existing=fresh)


def lines(session: Session, demand_ids: Collection[int]) -> dict[int, list[DemandLine]]:
    found: dict[int, list[DemandLine]] = {}
    for row in session.scalars(
        select(DemandLine).where(DemandLine.demand_id.in_(demand_ids)).order_by(DemandLine.id)
    ):
        found.setdefault(row.demand_id, []).append(row)
    return found


def search(
    session: Session, actor: Actor, statuses: Collection[str], offset: int, limit: int
) -> Sequence[Demand]:
    return session.scalars(
        select(Demand)
        .where(Demand.status.in_(statuses), *visible(actor))
        .order_by(Demand.start_date, Demand.id)
        .offset(offset)
        .limit(limit)
    ).all()


def count_waiting(session: Session, actor: Actor) -> int:
    waiting = UNFINISHED if actor.role == "hr" else UNFINISHED[1:]
    query = select(func.count(Demand.id)).where(Demand.status.in_(waiting), *visible(actor))
    return session.scalar(query) or 0


def by_client_key(session: Session, user_id: int, key: str) -> Demand | None:
    return session.scalar(
        select(Demand).where(Demand.created_by == user_id, Demand.client_key == key)
    )


def replacement_of(session: Session, assignment_id: int) -> Demand | None:
    return session.scalar(
        select(Demand).where(
            Demand.replaces_assignment_id == assignment_id, Demand.status != "CANCELLED"
        )
    )


def open_places(session: Session, actor: Actor) -> dict[int, int]:
    """People still to find for accepted requests, by industry."""
    rows = session.execute(
        select(Demand.industry_id, func.sum(DemandLine.quantity - DemandLine.filled))
        .join(DemandLine, DemandLine.demand_id == Demand.id)
        .where(Demand.status.in_(FILLING), *visible(actor))
        .group_by(Demand.industry_id)
    )
    return {industry_id: int(places) for industry_id, places in rows}
