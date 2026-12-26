from datetime import date, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date, shift_window
from app.core.errors import Conflict, NotFound
from app.core.permissions import Actor, Role
from app.modules.attendance import repository
from app.modules.attendance.models import RosterEntry, Shift
from app.modules.attendance.repository import Counts
from app.modules.attendance.schemas import (
    Board,
    MoveTarget,
    OwnShift,
    Person,
    PersonStatus,
    Phase,
    ShiftCard,
    ShiftPeople,
)
from app.modules.industries import service as industries
from app.modules.workers import service as workers

BOARD_ROLES: tuple[Role, ...] = ("admin", "area_manager", "hr")
MOVE_ROLES: tuple[Role, ...] = ("admin", "area_manager")
LATE_AFTER = timedelta(minutes=15)
# Keep a finished overnight shift on the board while people are still leaving.
LINGER = timedelta(minutes=30)


def _phase(now: datetime, starts_at: datetime, ends_at: datetime) -> Phase:
    if now < starts_at:
        return "UPCOMING"
    return "ON_NOW" if now < ends_at else "ENDED"


def _board_date(shift: Shift, now: datetime) -> date:
    """Yesterday while an overnight shift is still running, otherwise today."""
    today = ist_date(now)
    yesterday = today - timedelta(days=1)
    _, ends_at = shift_window(yesterday, shift.start_time, shift.end_time)
    overnight = ist_date(ends_at) > yesterday
    return yesterday if overnight and now < ends_at + LINGER else today


def _card(shift: Shift, industry: str, work_date: date, counts: Counts, now: datetime) -> ShiftCard:
    starts_at, ends_at = shift_window(work_date, shift.start_time, shift.end_time)
    phase = _phase(now, starts_at, ends_at)
    return ShiftCard(
        shift_id=shift.id,
        industry_id=shift.industry_id,
        industry=industry,
        code=shift.code,
        work_date=work_date,
        starts_at=starts_at,
        ends_at=ends_at,
        phase=phase,
        rostered=counts.rostered,
        on_site=counts.arrived - counts.left,
        left=counts.left,
        late=counts.late,
        missing=0 if phase == "UPCOMING" else counts.rostered - counts.arrived,
    )


def live_board(
    session: Session, actor: Actor, now: datetime, industry_id: int | None = None
) -> Board:
    actor.require(*BOARD_ROLES)
    dated = [(s, _board_date(s, now)) for s in repository.shifts(session, actor, industry_id)]
    names = industries.names(session, {s.industry_id for s, _ in dated})
    counts = repository.counts(session, {s.id for s, _ in dated}, {d for _, d in dated}, LATE_AFTER)
    cards = [
        _card(s, names[s.industry_id], d, counts.get((s.id, d), Counts()), now) for s, d in dated
    ]
    cards.sort(key=lambda c: (c.industry, c.starts_at))
    running = [c for c in cards if c.phase == "ON_NOW"]
    return Board(
        as_of=now,
        on_site=sum(c.on_site for c in cards),
        missing=sum(c.missing for c in running),
        late=sum(c.late for c in running),
        upcoming=sum(c.rostered for c in cards if c.phase == "UPCOMING"),
        shifts=cards,
    )


def visible_industries(session: Session, actor: Actor) -> dict[int, str]:
    actor.require(*BOARD_ROLES)
    seen = {shift.industry_id for shift in repository.shifts(session, actor)}
    return industries.names(session, seen)


def own_shifts(session: Session, actor: Actor, now: datetime) -> list[OwnShift]:
    """A worker's current and next shifts. Only ever their own."""
    if actor.worker_id is None:
        return []
    entries = repository.worker_entries(session, actor.worker_id, now, limit=3)
    names = industries.names(session, {shift.industry_id for _, shift in entries})
    return [
        OwnShift(
            industry=names[shift.industry_id],
            code=shift.code,
            work_date=entry.work_date,
            starts_at=entry.starts_at,
            ends_at=entry.ends_at,
            phase=_phase(now, entry.starts_at, entry.ends_at),
        )
        for entry, shift in entries
    ]


def _status(
    entry: RosterEntry, in_at: datetime | None, out_at: datetime | None, now: datetime
) -> PersonStatus:
    if out_at:
        return "LEFT"
    if in_at:
        return "ON_SITE"
    if now < entry.starts_at:
        return "EXPECTED"
    return "NOT_ARRIVED" if now < entry.ends_at else "ABSENT"


def _move_targets(
    session: Session, actor: Actor, shift: Shift, work_date: date, now: datetime
) -> list[MoveTarget]:
    targets: list[MoveTarget] = []
    if actor.role not in MOVE_ROLES:
        return targets
    for other in repository.shifts(session, actor, shift.industry_id):
        starts_at, ends_at = shift_window(work_date, other.start_time, other.end_time)
        if other.id != shift.id and now < ends_at:
            targets.append(
                MoveTarget(shift_id=other.id, code=other.code, starts_at=starts_at, ends_at=ends_at)
            )
    return targets


def shift_people(
    session: Session, actor: Actor, shift_id: int, work_date: date, now: datetime
) -> ShiftPeople:
    actor.require(*BOARD_ROLES)
    shift = repository.shift(session, actor, shift_id)
    if shift is None:
        raise NotFound("shift_not_found")
    rows = repository.people(session, shift_id, work_date)
    details = workers.get_many(session, [entry.worker_id for entry, _, _ in rows])
    targets = _move_targets(session, actor, shift, work_date, now)
    people = []
    for entry, in_at, out_at in rows:
        worker = details[entry.worker_id]
        people.append(
            Person(
                roster_id=entry.id,
                worker_code=worker.code,
                name=worker.full_name,
                skill=worker.skill,
                status=_status(entry, in_at, out_at, now),
                late=in_at is not None and in_at > entry.starts_at + LATE_AFTER,
                in_at=in_at,
                out_at=out_at,
                moved=entry.moved_from_shift_id is not None,
                can_move=in_at is None and bool(targets),
            )
        )
    order = ("NOT_ARRIVED", "ABSENT", "ON_SITE", "EXPECTED", "LEFT")
    people.sort(key=lambda p: (order.index(p.status), p.name, p.worker_code))
    name = industries.names(session, [shift.industry_id])[shift.industry_id]
    counts = Counts(
        rostered=len(people),
        arrived=sum(p.in_at is not None for p in people),
        left=sum(p.out_at is not None for p in people),
        late=sum(p.late for p in people),
    )
    return ShiftPeople(
        shift=_card(shift, name, work_date, counts, now), people=people, move_targets=targets
    )


def move_worker(
    session: Session, actor: Actor, roster_id: int, to_shift_id: int, now: datetime
) -> None:
    """Move one person to another shift of the same industry, for the same work date."""
    actor.require(*MOVE_ROLES)
    entry = repository.lock_entry(session, actor, roster_id)
    if entry is None:
        raise NotFound("roster_not_found")
    current = repository.shift(session, actor, entry.shift_id)
    target = repository.shift(session, actor, to_shift_id)
    if current is None or target is None:
        raise NotFound("shift_not_found")
    if target.id == current.id:
        return  # A repeated tap changes nothing.
    if target.industry_id != current.industry_id:
        raise Conflict("other_industry")
    if repository.has_punch(session, entry.id):
        raise Conflict("already_punched")
    starts_at, ends_at = shift_window(entry.work_date, target.start_time, target.end_time)
    if ends_at <= now:
        raise Conflict("shift_ended")
    entry.moved_from_shift_id = current.id
    entry.moved_at = now
    entry.shift_id = target.id
    entry.starts_at, entry.ends_at = starts_at, ends_at
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("shift_overlap") from exc
