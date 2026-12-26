from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import ScalarSelect, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import IST, shift_window
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.modules.attendance import service
from app.modules.attendance.models import Punch, RosterEntry, Shift
from app.modules.workers.models import Worker
from app.sample.live import tick
from app.sample.seed import seed
from tests.conftest import NOW


def count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


ADMIN = Actor(user_id=1, name="Admin", role="admin")


def upcoming_entry(session: Session, code: str = "C") -> RosterEntry:
    return session.scalars(
        select(RosterEntry)
        .join(Shift, Shift.id == RosterEntry.shift_id)
        .where(Shift.code == code, RosterEntry.work_date == NOW.date(), RosterEntry.starts_at > NOW)
        .order_by(RosterEntry.id)
    ).first() or pytest.fail("no upcoming entry")


def sibling(session: Session, entry: RosterEntry, code: str) -> Shift:
    industry = select(Shift.industry_id).where(Shift.id == entry.shift_id).scalar_subquery()
    return session.scalars(
        select(Shift).where(Shift.industry_id == industry, Shift.code == code)
    ).one()


def test_shift_window_crosses_midnight_in_ist() -> None:
    day = date(2026, 12, 23)
    assert shift_window(day, time(22), time(6)) == (
        datetime(2026, 12, 23, 16, 30, tzinfo=UTC),
        datetime(2026, 12, 24, 0, 30, tzinfo=UTC),
    )
    assert shift_window(day, time(16), time(0))[1] == datetime(2026, 12, 24, tzinfo=IST)


def test_night_shift_stays_on_yesterdays_date_until_it_ends(sample: Session) -> None:
    def night(hour: int, minute: int = 0) -> tuple[date, str]:
        now = datetime(2026, 12, 24, hour, minute, tzinfo=IST)
        board = service.live_board(sample, ADMIN, now)
        card = next(c for c in board.shifts if c.industry == "Aravali Auto Parts" and c.code == "C")
        return card.work_date, card.phase

    assert night(0, 1) == (date(2026, 12, 23), "ON_NOW")
    assert night(5, 59) == (date(2026, 12, 23), "ON_NOW")
    assert night(6, 10) == (date(2026, 12, 23), "ENDED")
    assert night(6, 30) == (date(2026, 12, 24), "UPCOMING")


def test_board_and_people_agree(sample: Session) -> None:
    board = service.live_board(sample, ADMIN, NOW)
    assert len(board.shifts) == 48
    assert board.on_site > 0 and board.missing > 0 and board.upcoming > 0
    for card in board.shifts:
        assert service.shift_people(sample, ADMIN, card.shift_id, card.work_date, NOW).shift == card


def test_sample_data_can_be_loaded_twice(sample: Session) -> None:
    before = [count(sample, m) for m in (Worker, Shift, RosterEntry, Punch)]
    assert before[0] == 1244
    seed(sample, NOW)
    assert [count(sample, m) for m in (Worker, Shift, RosterEntry, Punch)] == before


def test_punches_follow_the_clock(sample: Session) -> None:
    before = count(sample, Punch)
    tick(sample, NOW + timedelta(minutes=20))
    assert count(sample, Punch) > before
    latest = sample.scalar(select(func.max(Punch.at)))
    assert latest is not None and latest <= NOW + timedelta(minutes=20)


def test_the_roster_repeats_every_punch(sample: Session) -> None:
    """Boards read the copy on the roster, which the database keeps in step."""

    def differences() -> int:
        def punched(kind: str) -> ScalarSelect[datetime]:
            return (
                select(Punch.at)
                .where(Punch.roster_entry_id == RosterEntry.id, Punch.kind == kind)
                .scalar_subquery()
            )

        differs = or_(
            RosterEntry.in_at.is_distinct_from(punched("IN")),
            RosterEntry.out_at.is_distinct_from(punched("OUT")),
        )
        return sample.scalar(select(func.count(RosterEntry.id)).where(differs)) or 0

    assert sample.scalar(select(func.count(RosterEntry.out_at)))
    assert differences() == 0
    left = sample.scalars(select(Punch).where(Punch.kind == "OUT").limit(2)).all()
    sample.delete(left[0])
    left[1].at += timedelta(minutes=3)
    sample.flush()
    assert differences() == 0


def test_move_changes_shift_and_times(sample: Session) -> None:
    entry = upcoming_entry(sample)
    old_shift, target = entry.shift_id, sibling(sample, entry, "B")
    service.move_worker(sample, ADMIN, entry.id, target.id, NOW)
    sample.refresh(entry)
    assert entry.shift_id == target.id and entry.moved_from_shift_id == old_shift
    window = shift_window(entry.work_date, target.start_time, target.end_time)
    assert (entry.starts_at, entry.ends_at) == window
    moved_at = entry.moved_at
    service.move_worker(sample, ADMIN, entry.id, target.id, NOW + timedelta(minutes=1))
    sample.refresh(entry)
    assert entry.moved_at == moved_at  # double tap


def test_move_is_refused_when_not_allowed(sample: Session) -> None:
    entry = upcoming_entry(sample)
    own, other = entry.shift_id, sibling(sample, entry, "A")

    def refused(kind: type[AppError], code: str, roster: int, shift: int) -> None:
        with pytest.raises(kind) as caught:
            service.move_worker(sample, ADMIN, roster, shift, NOW)
        assert caught.value.code == code
        sample.rollback()

    foreign = sample.scalars(
        select(Shift.id).where(Shift.industry_id != other.industry_id).limit(1)
    ).one()
    punched = sample.scalars(
        select(RosterEntry).join(Punch, Punch.roster_entry_id == RosterEntry.id).limit(1)
    ).one()
    punched_target = next(
        s for c in "AB" if (s := sibling(sample, punched, c)).id != punched.shift_id
    )
    refused(NotFound, "roster_not_found", 10**9, other.id)
    refused(Conflict, "other_industry", entry.id, foreign)
    refused(Conflict, "already_punched", punched.id, punched_target.id)
    refused(Conflict, "shift_ended", entry.id, other.id)
    sample.refresh(entry)
    assert entry.shift_id == own


def test_move_cannot_overlap_the_previous_night(sample: Session) -> None:
    # Night shift on the 23rd ends on the 24th at 06:00 or later; make that day's shift clash.
    entry = upcoming_entry(sample)
    tomorrow = sample.scalar(
        select(RosterEntry).where(
            RosterEntry.worker_id == entry.worker_id,
            RosterEntry.work_date == entry.work_date + timedelta(days=1),
        )
    )
    assert tomorrow is not None
    morning = sibling(sample, entry, "A")
    sample.execute(
        update(Shift).where(Shift.id == morning.id).values(start_time=time(5), end_time=time(13))
    )
    sample.commit()
    with pytest.raises(Conflict) as caught:
        service.move_worker(sample, ADMIN, tomorrow.id, morning.id, NOW)
    assert caught.value.code == "shift_overlap"


def test_database_blocks_overlap(sample: Session) -> None:
    entry = upcoming_entry(sample)
    with pytest.raises(IntegrityError, match="no_overlap"):
        sample.add(
            RosterEntry(
                area_id=entry.area_id,
                worker_id=entry.worker_id,
                shift_id=entry.shift_id,
                work_date=entry.work_date + timedelta(days=30),
                starts_at=entry.starts_at + timedelta(hours=1),
                ends_at=entry.ends_at + timedelta(hours=1),
            )
        )
        sample.flush()
