"""A real arrival or departure at a gate, by face or fingerprint.

The first punch of a shift is IN and the last one is OUT, so breaks in between do no harm. Punches
may come late, twice or in the wrong order (a machine without a network sends hours later) and the
result is the same.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date, shift_window
from app.core.errors import Conflict
from app.modules.allocation import service as allocation
from app.modules.attendance import repository
from app.modules.attendance.models import Punch, RosterEntry, Shift

EARLY = timedelta(hours=2)
AFTER = timedelta(hours=6)  # overtime
SAME = timedelta(minutes=5)  # a second touch, not a departure


@dataclass(frozen=True)
class Punched:
    kind: str  # IN, OUT, or SAME when it was counted before
    at: datetime


def _shift_now(session: Session, industry_id: int, at: datetime) -> tuple[Shift, datetime] | None:
    """The shift someone without a plan has come for: the one that starts nearest to now."""

    def possible() -> Iterator[tuple[timedelta, int, Shift, datetime]]:
        for shift in repository.of_industry(session, industry_id):
            for days in (-1, 0, 1):
                day = ist_date(at) + timedelta(days=days)
                starts_at, ends_at = shift_window(day, shift.start_time, shift.end_time)
                if starts_at - EARLY <= at < ends_at:
                    yield abs(at - starts_at), shift.id, shift, starts_at

    best = min(possible(), key=lambda item: item[:2], default=None)
    return (best[2], best[3]) if best else None


def _entry(
    session: Session, industry_id: int, area_id: int, worker_id: int, at: datetime
) -> RosterEntry:
    """The planned shift this punch belongs to, or a new one if nobody planned this person."""
    near = repository.lock_near(session, industry_id, worker_id, at + EARLY, at - AFTER)
    inside = [e for e in near if e.in_at is not None and e.out_at is None]
    due = [e for e in near if e.in_at is None and at < e.ends_at]
    if found := inside or due or near:
        return found[0]
    choice = _shift_now(session, industry_id, at)
    if choice is None:
        raise Conflict("no_shift_now")
    shift, starts_at = choice
    day = ist_date(starts_at)
    if not any(
        job.industry_id == industry_id
        for job in allocation.jobs_between(session, worker_id, day, day)
    ):
        raise Conflict("not_at_industry")
    starts_at, ends_at = shift_window(day, shift.start_time, shift.end_time)
    entry = RosterEntry(
        area_id=area_id,
        worker_id=worker_id,
        shift_id=shift.id,
        work_date=day,
        starts_at=starts_at,
        ends_at=ends_at,
    )
    try:
        with session.begin_nested():
            session.add(entry)
    except IntegrityError as exc:  # planned that day for another shift, or somewhere else
        raise Conflict("other_shift") from exc
    return entry


def punch(
    session: Session, industry_id: int, area_id: int, worker_id: int, at: datetime, device_id: int
) -> Punched:
    """Count one arrival or departure. The caller has checked the device, and commits."""
    repository.lock_worker(session, worker_id)
    entry = _entry(session, industry_id, area_id, worker_id, at)
    known = repository.punches(session, entry.id)
    first, last = known.get("IN"), known.get("OUT")

    def put(kind: str, moment: datetime) -> Punched:
        row = known.get(kind) or Punch(roster_entry_id=entry.id, kind=kind)
        row.at, row.device_id = moment, device_id
        session.add(row)
        session.flush()
        return Punched(kind, moment)

    if first is None:
        return put("IN", at)
    if at < first.at - SAME:  # an earlier one that arrived late
        if last is None:
            put("OUT", first.at)
        return put("IN", at)
    if at <= first.at + SAME:
        return Punched("SAME", first.at)
    if last is not None and at <= last.at:
        return Punched("SAME", last.at)
    return put("OUT", at)
