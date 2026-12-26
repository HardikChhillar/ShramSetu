"""Queries for attendance sheets, days, corrections and disputes."""

from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, Date, and_, cast, delete, false, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.allocation.models import Assignment
from app.modules.attendance.models import (
    WORKED,
    Attendance,
    AttendanceCorrection,
    AttendanceDispute,
    AttendanceSheet,
    RosterEntry,
    Shift,
)


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Sheets for staff and HR. Workers reach their own days through `worker_days`."""
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [AttendanceSheet.area_id.in_(actor.area_ids)]
    if actor.role == "hr":
        return [AttendanceSheet.industry_id == actor.industry_id]
    return [false()]


def visible_disputes(actor: Actor) -> list[ColumnElement[bool]]:
    """Never HR: a worker must be able to complain about what the industry sent."""
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [AttendanceDispute.area_id.in_(actor.area_ids)]
    if actor.role == "worker" and actor.worker_id is not None:
        return [AttendanceDispute.worker_id == actor.worker_id]
    return [false()]


# --- sheets


def sheet(session: Session, shift_id: int, work_date: date) -> AttendanceSheet | None:
    """For a shift whose access has been checked."""
    return session.scalar(
        select(AttendanceSheet).where(
            AttendanceSheet.shift_id == shift_id, AttendanceSheet.work_date == work_date
        )
    )


def lock_or_start(
    session: Session, shift: Shift, work_date: date, user_id: int, now: datetime
) -> AttendanceSheet:
    """Two people sending the same new sheet take turns instead of failing."""
    session.execute(
        insert(AttendanceSheet)
        .values(
            area_id=shift.area_id,
            industry_id=shift.industry_id,
            shift_id=shift.id,
            work_date=work_date,
            status="SUBMITTED",
            version=0,
            submitted_by=user_id,
            submitted_at=now,
        )
        .on_conflict_do_nothing()
    )
    return session.scalars(
        select(AttendanceSheet)
        .where(AttendanceSheet.shift_id == shift.id, AttendanceSheet.work_date == work_date)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def lock_sheets(session: Session, actor: Actor, ids: Collection[int]) -> Sequence[AttendanceSheet]:
    return session.scalars(
        select(AttendanceSheet)
        .where(AttendanceSheet.id.in_(ids), *visible(actor))
        .order_by(AttendanceSheet.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()


def sheets_on(
    session: Session, shift_ids: Collection[int], work_date: date
) -> dict[int, AttendanceSheet]:
    rows = session.scalars(
        select(AttendanceSheet).where(
            AttendanceSheet.shift_id.in_(shift_ids), AttendanceSheet.work_date == work_date
        )
    )
    return {row.shift_id: row for row in rows}


def search(
    session: Session, actor: Actor, status: str, offset: int, limit: int
) -> Sequence[AttendanceSheet]:
    """Oldest first while they wait, otherwise latest first."""
    day = AttendanceSheet.work_date
    return session.scalars(
        select(AttendanceSheet)
        .where(AttendanceSheet.status == status, *visible(actor))
        .order_by(day if status == "SUBMITTED" else day.desc(), AttendanceSheet.id)
        .offset(offset)
        .limit(limit)
    ).all()


def count_waiting(session: Session, actor: Actor, status: str) -> int:
    query = select(func.count(AttendanceSheet.id)).where(
        AttendanceSheet.status == status, *visible(actor)
    )
    return session.scalar(query) or 0


def totals(
    session: Session, sheet_ids: Collection[int]
) -> dict[int, dict[str, tuple[int, Decimal]]]:
    """People and overtime hours by mark, for each sheet."""
    found: dict[int, dict[str, tuple[int, Decimal]]] = {}
    rows = session.execute(
        select(Attendance.sheet_id, Attendance.status, func.count(), func.sum(Attendance.overtime))
        .where(Attendance.sheet_id.in_(sheet_ids))
        .group_by(Attendance.sheet_id, Attendance.status)
    )
    for sheet_id, status, people, hours in rows:
        found.setdefault(sheet_id, {})[status] = (people, hours)
    return found


# --- days


def rostered(
    session: Session, worker_ids: Collection[int], work_date: date
) -> dict[int, RosterEntry]:
    rows = session.scalars(
        select(RosterEntry).where(
            RosterEntry.worker_id.in_(worker_ids), RosterEntry.work_date == work_date
        )
    )
    return {row.worker_id: row for row in rows}


def marks(session: Session, worker_ids: Collection[int], work_date: date) -> dict[int, Attendance]:
    rows = session.scalars(
        select(Attendance).where(
            Attendance.worker_id.in_(worker_ids), Attendance.work_date == work_date
        )
    )
    return {row.worker_id: row for row in rows}


def put(session: Session, rows: Sequence[Mapping[str, Any]]) -> int:
    """Add or replace marks; returns how many were written. One that already belongs to another
    sheet is left alone and not counted."""
    if not rows:
        return 0
    new = insert(Attendance)
    done = session.scalars(
        new.on_conflict_do_update(
            index_elements=["worker_id", "work_date"],
            set_={
                "status": new.excluded.status,
                "overtime": new.excluded.overtime,
                "assignment_id": new.excluded.assignment_id,
            },
            where=Attendance.sheet_id == new.excluded.sheet_id,
        ).returning(Attendance.id),
        list(rows),
    )
    return len(done.all())


def remove(session: Session, sheet_id: int, worker_ids: Collection[int]) -> None:
    session.execute(
        delete(Attendance).where(
            Attendance.sheet_id == sheet_id, Attendance.worker_id.in_(worker_ids)
        )
    )


def has_unmarked(session: Session, sheet: AttendanceSheet) -> bool:
    """Whether someone planned on this shift, and still working here, has no mark that day."""
    query = (
        select(RosterEntry.id)
        .join(Assignment, Assignment.worker_id == RosterEntry.worker_id)
        .where(
            RosterEntry.shift_id == sheet.shift_id,
            RosterEntry.work_date == sheet.work_date,
            Assignment.industry_id == sheet.industry_id,
            ~Assignment.cancelled,
            Assignment.start_date <= sheet.work_date,
            or_(Assignment.end_date.is_(None), Assignment.end_date >= sheet.work_date),
            ~select(Attendance.id)
            .where(
                Attendance.worker_id == RosterEntry.worker_id,
                Attendance.work_date == RosterEntry.work_date,
            )
            .exists(),
        )
        .limit(1)
    )
    return session.scalar(query) is not None


def stray(session: Session, sheet: AttendanceSheet) -> list[int]:
    """People on the sheet whose job was ended before that day, after they were marked."""
    return list(
        session.scalars(
            select(Attendance.worker_id)
            .join(Assignment, Assignment.id == Attendance.assignment_id)
            .where(
                Attendance.sheet_id == sheet.id,
                or_(Assignment.cancelled, Assignment.end_date < sheet.work_date),
            )
        )
    )


def recount(session: Session, sheet_ids: Collection[int]) -> None:
    """Store the totals of sheets again. Not audited: they only repeat the marks."""
    mark = Attendance.status
    of_sheet = Attendance.sheet_id == AttendanceSheet.id
    due = select(func.count()).where(of_sheet, mark.in_((*WORKED, "ABSENT")))
    worked = select(
        func.count().filter(mark == "PRESENT") + func.count().filter(mark == "HALF_DAY") * 0.5
    ).where(of_sheet)
    session.flush()
    session.execute(
        update(AttendanceSheet)
        .where(AttendanceSheet.id.in_(sheet_ids))
        .values(people_due=due.scalar_subquery(), people_worked=worked.scalar_subquery())
        .execution_options(synchronize_session=False)
    )


def daily(
    session: Session, actor: Actor, first: date, last: date
) -> list[tuple[int, date, int, Decimal]]:
    """Industry, day, people due and people who worked, from approved sheets."""
    query = (
        select(
            AttendanceSheet.industry_id,
            AttendanceSheet.work_date,
            func.sum(AttendanceSheet.people_due),
            func.sum(AttendanceSheet.people_worked),
        )
        .where(
            AttendanceSheet.status == "APPROVED",
            AttendanceSheet.work_date.between(first, last),
            *visible(actor),
        )
        .group_by(AttendanceSheet.industry_id, AttendanceSheet.work_date)
    )
    return list(session.execute(query).tuples())


def has_marks(session: Session, sheet_id: int) -> bool:
    query = select(Attendance.id).where(Attendance.sheet_id == sheet_id).limit(1)
    return session.scalar(query) is not None


def day(
    session: Session, worker_id: int, work_date: date, lock: bool = False
) -> tuple[Attendance, AttendanceSheet] | None:
    query = (
        select(Attendance, AttendanceSheet)
        .join(AttendanceSheet, AttendanceSheet.id == Attendance.sheet_id)
        .where(Attendance.worker_id == worker_id, Attendance.work_date == work_date)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = session.execute(query).tuples().first()
    return row


def worker_days(
    session: Session, worker_id: int, first: date, last: date
) -> Sequence[tuple[Attendance, AttendanceSheet]]:
    return (
        session.execute(
            select(Attendance, AttendanceSheet)
            .join(AttendanceSheet, AttendanceSheet.id == Attendance.sheet_id)
            .where(
                Attendance.worker_id == worker_id,
                Attendance.work_date.between(first, last),
            )
        )
        .tuples()
        .all()
    )


def days_worked(
    session: Session, worker_ids: Collection[int], after: date, until: date
) -> dict[int, int]:
    rows = session.execute(
        select(Attendance.worker_id, func.count())
        .join(AttendanceSheet, AttendanceSheet.id == Attendance.sheet_id)
        .where(
            Attendance.worker_id.in_(worker_ids),
            Attendance.work_date > after,
            Attendance.work_date <= until,
            Attendance.status.in_(WORKED),
            AttendanceSheet.status == "APPROVED",
        )
        .group_by(Attendance.worker_id)
    )
    return {worker_id: days for worker_id, days in rows}


def blank_days(
    session: Session, industry_id: int, first: date, last: date
) -> list[tuple[date, int]]:
    if last < first:
        return []
    days = func.generate_series(first, last, timedelta(days=1)).table_valued("day").render_derived()
    on = cast(days.c.day, Date)
    here = and_(
        Assignment.industry_id == industry_id,
        ~Assignment.cancelled,
    )
    # Counted from these workers' own days. A "not exists" for each day read the whole table.
    entered = dict(
        session.execute(
            select(Attendance.work_date, func.count())
            .join(Assignment, Assignment.worker_id == Attendance.worker_id)
            .where(
                here,
                Attendance.work_date.between(first, last),
                Assignment.start_date <= Attendance.work_date,
                or_(Assignment.end_date.is_(None), Assignment.end_date >= Attendance.work_date),
            )
            .group_by(Attendance.work_date)
        )
        .tuples()
        .all()
    )
    rows = session.execute(
        select(on, func.count())
        .select_from(days)
        .join(
            Assignment,
            and_(
                here,
                Assignment.start_date <= on,
                or_(Assignment.end_date.is_(None), Assignment.end_date >= on),
            ),
        )
        .group_by(on)
        .order_by(on)
    )
    left = [(day, people - entered.get(day, 0)) for day, people in rows]
    return [(day, people) for day, people in left if people]


class PaidDay(NamedTuple):
    worker_id: int
    assignment_id: int
    work_date: date
    status: str
    overtime: Decimal
    approved: bool


def days_of(session: Session, industry_id: int, first: date, last: date) -> list[PaidDay]:
    rows = session.execute(
        select(
            Attendance.worker_id,
            Attendance.assignment_id,
            Attendance.work_date,
            Attendance.status,
            Attendance.overtime,
            AttendanceSheet.status == "APPROVED",
        )
        .join(AttendanceSheet, AttendanceSheet.id == Attendance.sheet_id)
        .where(
            AttendanceSheet.industry_id == industry_id,
            AttendanceSheet.work_date.between(first, last),
        )
        .order_by(Attendance.work_date, Attendance.id)
    )
    return [PaidDay(*row) for row in rows]


def unapproved(session: Session, industry_id: int, first: date, last: date) -> int:
    query = select(func.count(AttendanceSheet.id)).where(
        AttendanceSheet.industry_id == industry_id,
        AttendanceSheet.work_date.between(first, last),
        AttendanceSheet.status != "APPROVED",
    )
    return session.scalar(query) or 0


def open_disputes(session: Session, industry_id: int, first: date, last: date) -> int:
    query = select(func.count(AttendanceDispute.id)).where(
        AttendanceDispute.industry_id == industry_id,
        AttendanceDispute.work_date.between(first, last),
        AttendanceDispute.status == "OPEN",
    )
    return session.scalar(query) or 0


def corrections(session: Session, attendance_id: int) -> Sequence[AttendanceCorrection]:
    return session.scalars(
        select(AttendanceCorrection)
        .where(AttendanceCorrection.attendance_id == attendance_id)
        .order_by(AttendanceCorrection.id)
    ).all()


# --- disputes


def dispute(
    session: Session, actor: Actor, worker_id: int, work_date: date, lock: bool = False
) -> AttendanceDispute | None:
    query = select(AttendanceDispute).where(
        AttendanceDispute.worker_id == worker_id,
        AttendanceDispute.work_date == work_date,
        *visible_disputes(actor),
    )
    return session.scalar(
        query.with_for_update().execution_options(populate_existing=True) if lock else query
    )


def disputes(
    session: Session, actor: Actor, open_only: bool, offset: int, limit: int
) -> Sequence[AttendanceDispute]:
    is_open = AttendanceDispute.status == "OPEN"
    order = AttendanceDispute.id if open_only else AttendanceDispute.id.desc()
    return session.scalars(
        select(AttendanceDispute)
        .where(is_open if open_only else ~is_open, *visible_disputes(actor))
        .order_by(order)
        .offset(offset)
        .limit(limit)
    ).all()


def own_disputes(
    session: Session, worker_id: int, first: date, last: date
) -> dict[date, AttendanceDispute]:
    rows = session.scalars(
        select(AttendanceDispute).where(
            AttendanceDispute.worker_id == worker_id,
            AttendanceDispute.work_date.between(first, last),
        )
    )
    return {row.work_date: row for row in rows}


def count_disputes(session: Session, actor: Actor) -> int:
    query = select(func.count(AttendanceDispute.id)).where(
        AttendanceDispute.status == "OPEN", *visible_disputes(actor)
    )
    return session.scalar(query) or 0
