from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import ColumnElement, false, func, select
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.attendance.models import Punch, RosterEntry, Shift


@dataclass(frozen=True)
class Counts:
    rostered: int = 0
    arrived: int = 0
    left: int = 0
    late: int = 0


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Conditions limiting Shift rows to what this person may see. Anything unlisted sees none."""
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [Shift.area_id.in_(actor.area_ids)]
    if actor.role == "hr":
        return [Shift.industry_id == actor.industry_id]
    return [false()]


def shifts(session: Session, actor: Actor, industry_id: int | None = None) -> Sequence[Shift]:
    query = select(Shift).where(*visible(actor))
    if industry_id is not None:
        query = query.where(Shift.industry_id == industry_id)
    return session.scalars(query.order_by(Shift.industry_id, Shift.start_time)).all()


def shift(session: Session, actor: Actor, shift_id: int) -> Shift | None:
    return session.scalar(select(Shift).where(Shift.id == shift_id, *visible(actor)))


def counts(
    session: Session,
    shift_ids: Collection[int],
    dates: Collection[date],
    late_after: timedelta,
) -> dict[tuple[int, date], Counts]:
    rows = session.execute(
        select(
            RosterEntry.shift_id,
            RosterEntry.work_date,
            func.count(RosterEntry.id),
            func.count(RosterEntry.in_at),
            func.count(RosterEntry.out_at),
            func.count().filter(RosterEntry.in_at > RosterEntry.starts_at + late_after),
        )
        .where(
            RosterEntry.shift_id.in_(shift_ids),
            RosterEntry.work_date.in_(dates),
        )
        .group_by(RosterEntry.shift_id, RosterEntry.work_date)
    )
    return {(s, d): Counts(total, came, left, late) for s, d, total, came, left, late in rows}


def people(
    session: Session, shift_id: int, work_date: date
) -> list[tuple[RosterEntry, datetime | None, datetime | None]]:
    rows = session.scalars(
        select(RosterEntry)
        .where(RosterEntry.shift_id == shift_id, RosterEntry.work_date == work_date)
        .execution_options(populate_existing=True)
    )
    return [(entry, entry.in_at, entry.out_at) for entry in rows]


def worker_entries(
    session: Session, worker_id: int, ending_after: datetime, limit: int
) -> Sequence[tuple[RosterEntry, Shift]]:
    return (
        session.execute(
            select(RosterEntry, Shift)
            .join(Shift, Shift.id == RosterEntry.shift_id)
            .where(RosterEntry.worker_id == worker_id, RosterEntry.ends_at > ending_after)
            .order_by(RosterEntry.starts_at)
            .limit(limit)
        )
        .tuples()
        .all()
    )


def lock_entry(session: Session, actor: Actor, roster_id: int) -> RosterEntry | None:
    return session.scalar(
        select(RosterEntry)
        .join(Shift, Shift.id == RosterEntry.shift_id)
        .where(RosterEntry.id == roster_id, *visible(actor))
        .with_for_update(of=RosterEntry)
    )


def has_punch(session: Session, roster_id: int) -> bool:
    query = select(Punch.id).where(Punch.roster_entry_id == roster_id).limit(1)
    return session.scalar(query) is not None


# --- punches at a gate


def lock_worker(session: Session, worker_id: int) -> None:
    """Two gates, or a repeated send, cannot count the same person at the same moment."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"punch:{worker_id}"))))


def of_industry(session: Session, industry_id: int) -> Sequence[Shift]:
    """For a gate, whose device has been checked."""
    return session.scalars(select(Shift).where(Shift.industry_id == industry_id)).all()


def lock_near(
    session: Session, industry_id: int, worker_id: int, starts_by: datetime, ends_from: datetime
) -> Sequence[RosterEntry]:
    return session.scalars(
        select(RosterEntry)
        .join(Shift, Shift.id == RosterEntry.shift_id)
        .where(
            Shift.industry_id == industry_id,
            RosterEntry.worker_id == worker_id,
            RosterEntry.starts_at <= starts_by,
            RosterEntry.ends_at >= ends_from,
        )
        .order_by(RosterEntry.starts_at.desc())
        .with_for_update(of=RosterEntry)
        .execution_options(populate_existing=True)
    ).all()


def punches(session: Session, roster_id: int) -> dict[str, Punch]:
    query = select(Punch).where(Punch.roster_entry_id == roster_id)
    return {punch.kind: punch for punch in session.scalars(query)}
