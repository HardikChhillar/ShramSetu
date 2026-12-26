"""Keeps sample shifts in step with the real clock.

Each sample person has a fixed plan (absent, on time, late) derived from their roster id, so running
this at any moment gives a believable picture of right now, and running it twice adds nothing.
"""

import random
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.clock import ist_date, shift_window
from app.modules.attendance.models import Punch, RosterEntry, Shift
from app.modules.gate.models import FaceProfile
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from app.sample.data import SHIFT_MIX


def planned_punches(entry: RosterEntry) -> tuple[datetime, datetime] | None:
    rng = random.Random(f"shramsetu-{entry.id}")
    if rng.random() < 0.06:
        return None
    arrive = timedelta(seconds=round(rng.triangular(-25 * 60, 40 * 60, -6 * 60)))
    leave = timedelta(seconds=rng.randrange(0, 20 * 60))
    return entry.starts_at + arrive, entry.ends_at + leave


def ensure_rosters(session: Session, now: datetime) -> None:
    """Roster yesterday, today and tomorrow; one weekly day off each."""
    today = ist_date(now)
    industries: Sequence[int] = session.scalars(
        select(Industry.id).where(Industry.is_sample).order_by(Industry.code)
    ).all()
    shifts = {(s.industry_id, s.code): s for s in session.scalars(select(Shift))}
    people = session.scalars(
        select(Worker).where(Worker.code.startswith("SAMPLE-W")).order_by(Worker.code)
    ).all()
    dates = [today + timedelta(days=d) for d in (-1, 0, 1)]
    done = set(
        session.execute(
            select(RosterEntry.worker_id, RosterEntry.work_date).where(
                RosterEntry.work_date.in_(dates)
            )
        ).tuples()
    )
    rows = []
    for index, person in enumerate(people):
        industry_id = industries[index % len(industries)]
        position = index // len(industries)
        shift = shifts[industry_id, SHIFT_MIX[position % len(SHIFT_MIX)]]
        for work_date in dates:
            if work_date.weekday() == position % 7 or (person.id, work_date) in done:
                continue
            starts_at, ends_at = shift_window(work_date, shift.start_time, shift.end_time)
            rows.append(
                {
                    "area_id": person.area_id,
                    "worker_id": person.id,
                    "shift_id": shift.id,
                    "work_date": work_date,
                    "starts_at": starts_at,
                    "ends_at": ends_at,
                }
            )
    if rows:
        session.execute(insert(RosterEntry).on_conflict_do_nothing(), rows)


def add_due_punches(session: Session, now: datetime) -> None:
    # Locked so that a person being moved to another shift cannot be punched in at the same time.
    entries = session.scalars(
        select(RosterEntry)
        .join(Worker, Worker.id == RosterEntry.worker_id)
        .where(
            Worker.is_sample,
            # Whoever tries the gate with their own face makes their own punches.
            Worker.id.not_in(select(FaceProfile.worker_id)),
            RosterEntry.starts_at < now + timedelta(hours=1),
            RosterEntry.ends_at > now - timedelta(days=2),
        )
        .order_by(RosterEntry.id)
        .with_for_update(of=RosterEntry)
    ).all()
    existing = set(
        session.execute(
            select(Punch.roster_entry_id, Punch.kind).where(
                Punch.roster_entry_id.in_([e.id for e in entries])
            )
        ).tuples()
    )
    rows = []
    for entry in entries:
        plan = planned_punches(entry)
        if plan is None:
            continue
        arrive = plan[0]
        # Someone moved onto a shift that is already running arrives after the move.
        if entry.moved_at is not None:
            arrive = max(arrive, entry.moved_at + timedelta(minutes=2))
        for kind, at in (("IN", arrive), ("OUT", plan[1])):
            if at <= now and (entry.id, kind) not in existing:
                rows.append({"roster_entry_id": entry.id, "kind": kind, "at": at})
    if rows:
        session.execute(insert(Punch).on_conflict_do_nothing(), rows)


def tick(session: Session, now: datetime) -> None:
    ensure_rosters(session, now)
    add_due_punches(session, now)
    session.commit()
