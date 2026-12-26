"""The attendance register that wages are paid from.

The industry sends a sheet per shift and day, our staff approve it, and the worker sees it and can
dispute a day. An approved day changes only through a correction that keeps the old value.
"""

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date, shift_window
from app.core.errors import AppError, Conflict, Forbidden, NotFound, TooLarge
from app.core.i18n import translate
from app.core.permissions import Actor
from app.core.redact import remove_long_numbers
from app.integrations.sms import SmsSender
from app.modules.allocation import service as allocation
from app.modules.allocation.models import Assignment
from app.modules.attendance import register_repository as repository
from app.modules.attendance.models import (
    CLAIMS,
    MARKS,
    SHEET_STATUSES,
    WORKED,
    Attendance,
    AttendanceCorrection,
    AttendanceDispute,
    AttendanceSheet,
    Shift,
)
from app.modules.attendance.register_repository import PaidDay
from app.modules.attendance.repository import people as punched_people
from app.modules.attendance.repository import shift as visible_shift
from app.modules.attendance.repository import shifts as visible_shifts
from app.modules.auth import accounts
from app.modules.imports.reading import MAX_FILE, BadFile, is_table, read
from app.modules.industries import service as industries
from app.modules.workers import service as workers
from app.modules.workers.models import Worker
from app.modules.workers.rules import parse_date

PAGE = 50
SHEET_PAGE = 100
UPLOAD_ROWS = 20_000
SHIFT_CODES = ("A", "B", "C", "G")
OLDEST = timedelta(days=62)
DISPUTE_WITHIN = timedelta(days=7)
MISSING_WITHIN = timedelta(days=31)
YEAR = timedelta(days=365)
JOURNEY_DAYS = 180


@dataclass(frozen=True)
class Mark:
    status: str
    overtime: Decimal = Decimal(0)


def mark(status: str, overtime: str) -> Mark:
    """A mark as typed: overtime in hours, by the half hour."""
    text = overtime.strip() or "0"
    if status not in MARKS:
        raise AppError("mark_invalid")
    if not re.fullmatch(r"[0-9]{1,2}(\.[0-9]{1,2})?", text):
        raise AppError("overtime_invalid")
    hours = Decimal(text)
    if hours > 12 or hours % Decimal("0.5"):
        raise AppError("overtime_invalid")
    if hours and status not in WORKED:
        raise AppError("overtime_absent")
    return Mark(status, hours)


# --- shifts of an industry


def set_shift(
    session: Session,
    actor: Actor,
    industry_id: int,
    code: str,
    start: time | None,
    end: time | None,
) -> None:
    """Add a shift or change its times. Days already planned keep their old times."""
    actor.require("hr", "area_manager", "admin")
    industry = industries.get(session, actor, industry_id)
    if code not in SHIFT_CODES or start is None or end is None or start == end:
        raise AppError("shift_invalid")
    found = next((s for s in visible_shifts(session, actor, industry.id) if s.code == code), None)
    if found is None:
        found = Shift(area_id=industry.area_id, industry_id=industry.id, code=code)
        session.add(found)
    found.start_time, found.end_time = start, end
    try:
        session.commit()
    except IntegrityError as exc:  # someone else added it at the same moment
        session.rollback()
        raise Conflict("shift_invalid") from exc


@dataclass(frozen=True)
class DayShift:
    shift: Shift
    sheet: AttendanceSheet | None
    totals: dict[str, tuple[int, Decimal]]
    started: bool


def day_overview(
    session: Session, actor: Actor, industry_id: int, work_date: date, now: datetime
) -> list[DayShift]:
    actor.require("hr", "area_manager", "admin")
    industry = industries.get(session, actor, industry_id)
    shifts = visible_shifts(session, actor, industry.id)
    sheets = repository.sheets_on(session, [s.id for s in shifts], work_date)
    totals = repository.totals(session, [sheet.id for sheet in sheets.values()])
    return [
        DayShift(
            shift=s,
            sheet=sheets.get(s.id),
            totals=totals.get(sheets[s.id].id, {}) if s.id in sheets else {},
            started=shift_window(work_date, s.start_time, s.end_time)[0] <= now,
        )
        for s in shifts
    ]


def blank_days(
    session: Session, actor: Actor, industry_id: int, on: date, now: datetime
) -> list[tuple[date, int]]:
    """Days of a month on which someone who works here has no entry, with how many people. Wages
    cannot be paid while there are any."""
    industry = industries.get(session, actor, industry_id)
    first = on.replace(day=1)
    end = (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
    return repository.blank_days(
        session, industry.id, first, min(end, ist_date(now) - timedelta(days=1))
    )


# --- one sheet


@dataclass(frozen=True)
class Row:
    worker: Worker
    mark: Mark | None
    suggested: bool  # from the punches, not yet sent
    extra: bool  # works here, but was not planned for this shift
    in_at: datetime | None
    out_at: datetime | None


@dataclass(frozen=True)
class Sheet:
    shift: Shift
    industry: str
    work_date: date
    starts_at: datetime
    ends_at: datetime
    sheet: AttendanceSheet | None
    totals: dict[str, tuple[int, Decimal]]
    rows: list[Row]
    unmarked: int  # planned people without a mark
    page: int
    pages: int


def _shift(session: Session, actor: Actor, shift_id: int) -> Shift:
    actor.require("hr", "area_manager", "admin")
    shift = visible_shift(session, actor, shift_id)
    if shift is None:
        raise NotFound("shift_not_found")
    return shift


def _planned(
    session: Session, shift: Shift, work_date: date
) -> tuple[dict[int, Assignment], set[int], set[int], dict[int, Attendance]]:
    """Everyone working at the industry that day; those planned on this shift; those planned on
    another one; and the marks they have."""
    here = {
        a.worker_id: a
        for a in allocation.at_industry(session, shift.industry_id, work_date, work_date)
    }
    roster = repository.rostered(session, here, work_date)
    planned = {w for w, entry in roster.items() if entry.shift_id == shift.id}
    return here, planned, set(roster) - planned, repository.marks(session, here, work_date)


def open_sheet(
    session: Session, actor: Actor, shift_id: int, work_date: date, page: int, now: datetime
) -> Sheet:
    shift = _shift(session, actor, shift_id)
    sheet = repository.sheet(session, shift.id, work_date)
    here, planned, elsewhere, marks = _planned(session, shift, work_date)
    own = {w: m for w, m in marks.items() if sheet is not None and m.sheet_id == sheet.id}
    listed = planned - (marks.keys() - own.keys()) | own.keys()
    others = here.keys() - listed - elsewhere - marks.keys()
    if sheet is not None and sheet.status == "APPROVED":
        others = set()
    starts_at, ends_at = shift_window(work_date, shift.start_time, shift.end_time)
    punches = {
        entry.worker_id: (in_at, out_at)
        for entry, in_at, out_at in punched_people(session, shift.id, work_date)
    }
    # Without a single punch the reader was probably not in use, so absence means nothing.
    reader_used = now >= ends_at and any(in_at for in_at, _ in punches.values())
    details = workers.get_many(session, listed | others)
    everyone = sorted(details.values(), key=lambda w: (w.id in others, w.full_name, w.code))
    pages = max(1, -(-len(everyone) // SHEET_PAGE))
    page = min(page, pages)
    rows = []
    for worker in everyone[(page - 1) * SHEET_PAGE : page * SHEET_PAGE]:
        in_at, out_at = punches.get(worker.id, (None, None))
        kept = own.get(worker.id)
        value = Mark(kept.status, kept.overtime) if kept else None
        suggested = None
        if value is None and worker.id in planned:
            suggested = Mark("PRESENT") if in_at else Mark("ABSENT") if reader_used else None
        rows.append(
            Row(
                worker=worker,
                mark=value or suggested,
                suggested=suggested is not None,
                extra=bool(listed) and worker.id in others,
                in_at=in_at,
                out_at=out_at,
            )
        )
    return Sheet(
        shift=shift,
        industry=industries.names(session)[shift.industry_id],
        work_date=work_date,
        starts_at=starts_at,
        ends_at=ends_at,
        sheet=sheet,
        totals=repository.totals(session, [sheet.id]).get(sheet.id, {}) if sheet else {},
        rows=rows,
        unmarked=len(planned - marks.keys()),
        page=page,
        pages=pages,
    )


def _check_day(shift: Shift, work_date: date, now: datetime) -> None:
    starts_at, _ = shift_window(work_date, shift.start_time, shift.end_time)
    if starts_at > now:
        raise AppError("day_not_started")
    if work_date < ist_date(now) - OLDEST:
        raise AppError("day_too_old")


def _write(
    session: Session,
    actor: Actor,
    shift: Shift,
    work_date: date,
    marks: Mapping[int, Mark],
    jobs: Mapping[int, int],
    cleared: Collection[int],
    now: datetime,
) -> None:
    """Put marks on a sheet and send it for approval. The caller commits."""
    sheet = repository.lock_or_start(session, shift, work_date, actor.user_id, now)
    if sheet.status == "APPROVED":
        raise Conflict("sheet_approved")
    repository.remove(session, sheet.id, {*cleared, *repository.stray(session, sheet)})
    rows = [
        {
            "area_id": shift.area_id,
            "sheet_id": sheet.id,
            "worker_id": worker_id,
            "assignment_id": jobs[worker_id],
            "work_date": work_date,
            "status": value.status,
            "overtime": value.overtime,
        }
        for worker_id, value in sorted(marks.items())
    ]
    if repository.put(session, rows) != len(rows):
        raise Conflict("marked_elsewhere")
    if not rows and not repository.has_marks(session, sheet.id):
        raise AppError("marks_needed")
    sheet.status, sheet.note = "SUBMITTED", None
    sheet.submitted_by, sheet.submitted_at = actor.user_id, now
    sheet.version += 1


def send(
    session: Session,
    actor: Actor,
    shift_id: int,
    work_date: date,
    marks: Mapping[int, Mark | None],
    now: datetime,
) -> None:
    """Send marks for some or all people of a shift; None takes someone off the sheet. Sending the
    same again changes nothing, so a retry on a weak network is safe."""
    shift = _shift(session, actor, shift_id)
    _check_day(shift, work_date, now)
    jobs = {
        a.worker_id: a.id
        for a in allocation.at_industry(session, shift.industry_id, work_date, work_date)
    }
    given = {worker: value for worker, value in marks.items() if value is not None}
    if not given.keys() <= jobs.keys():
        raise Conflict("not_at_industry")
    cleared = marks.keys() - given.keys()
    try:
        _write(session, actor, shift, work_date, given, jobs, cleared, now)
        session.commit()
    except AppError:
        session.rollback()
        raise


# --- upload

UPLOAD_MARKS = {
    "P": "PRESENT", "PRESENT": "PRESENT", "A": "ABSENT", "ABSENT": "ABSENT",
    "H": "HALF_DAY", "HD": "HALF_DAY", "HALF": "HALF_DAY", "HALFDAY": "HALF_DAY",
    "W": "WEEKLY_OFF", "WO": "WEEKLY_OFF", "OFF": "WEEKLY_OFF", "WEEKLYOFF": "WEEKLY_OFF",
    "PH": "HOLIDAY", "HOLIDAY": "HOLIDAY", "PAIDHOLIDAY": "HOLIDAY",
    "L": "PAID_LEAVE", "PL": "PAID_LEAVE", "LEAVE": "PAID_LEAVE", "PAIDLEAVE": "PAID_LEAVE",
}  # fmt: skip


def upload(
    session: Session, actor: Actor, industry_id: int, filename: str, content: bytes, now: datetime
) -> tuple[int, list[tuple[int, str]]]:
    """Send many shifts and days from a file: everything, or nothing if any row has a problem.
    Returns how many rows were sent and the problems, as (row number, error code)."""
    actor.require("hr", "area_manager", "admin")
    industry = industries.get(session, actor, industry_id)
    if not content:
        raise AppError("file_needed")
    if len(content) > MAX_FILE:
        raise TooLarge("file_too_big")
    if not is_table(filename, content):
        raise AppError("file_type")
    try:
        lines = []
        for line in read("attendance", filename, content):
            lines.append(line)
            if len(lines) > UPLOAD_ROWS:
                raise AppError("upload_too_long")
    except BadFile as exc:
        raise AppError(exc.code) from exc

    shifts = {s.code: s for s in visible_shifts(session, actor, industry.id)}
    today = ist_date(now)
    jobs: dict[int, list[Assignment]] = {}
    for job in allocation.at_industry(session, industry.id, today - OLDEST, today):
        jobs.setdefault(job.worker_id, []).append(job)
    codes = workers.by_codes(session, {values["worker_code"] for _, values in lines})
    sheets: dict[tuple[date, int], dict[int, Mark]] = {}
    shift_by_id = {s.id: s for s in shifts.values()}
    job_ids: dict[tuple[date, int], int] = {}
    problems: list[tuple[int, str]] = []
    for number, values in lines:
        try:
            worker = codes.get(values["worker_code"])
            # The same answer for unknown and for other industries' workers.
            if worker is None or worker.id not in jobs:
                raise AppError("not_at_industry")
            work_date = parse_date(values["work_date"])
            if work_date is None:
                raise AppError("date_needed")
            shift = shifts.get(values["shift"].upper())
            if shift is None:
                raise AppError("shift_not_found")
            _check_day(shift, work_date, now)
            job_id = next(
                (
                    a.id
                    for a in jobs[worker.id]
                    if a.start_date <= work_date and (a.end_date is None or a.end_date >= work_date)
                ),
                None,
            )
            if job_id is None:
                raise AppError("not_at_industry")
            if (work_date, worker.id) in job_ids:
                raise AppError("worker_repeated")
            status = UPLOAD_MARKS.get(re.sub(r"[^A-Z]", "", values["status"].upper()), "")
            value = mark(status, values.get("overtime", ""))
        except AppError as exc:
            problems.append((number, exc.code))
            continue
        job_ids[work_date, worker.id] = job_id
        sheets.setdefault((work_date, shift.id), {})[worker.id] = value
    if problems:
        return 0, problems
    try:
        for (work_date, shift_id), marks in sorted(sheets.items()):
            ids = {worker_id: job_ids[work_date, worker_id] for worker_id in marks}
            _write(session, actor, shift_by_id[shift_id], work_date, marks, ids, (), now)
        session.commit()
    except AppError:
        session.rollback()
        raise
    return len(job_ids), []


TEMPLATE = (
    "Worker Code,Date,Shift,Status,Overtime Hours\r\n"
    "SS-000001,25/12/2026,A,P,2\r\nSS-000002,25/12/2026,A,A,\r\n"
)


# --- approval


def queue(
    session: Session, actor: Actor, status: str, page: int
) -> tuple[Sequence[AttendanceSheet], bool]:
    actor.require("area_manager", "admin")
    status = status if status in SHEET_STATUSES else "SUBMITTED"
    found = repository.search(session, actor, status, (page - 1) * PAGE, PAGE + 1)
    return found[:PAGE], len(found) > PAGE


def count_waiting(session: Session, actor: Actor) -> int:
    """Sheets that wait for this person: to approve, or for HR, to correct."""
    status = "SENT_BACK" if actor.role == "hr" else "SUBMITTED"
    return repository.count_waiting(session, actor, status)


def totals(
    session: Session, sheets: Collection[AttendanceSheet]
) -> dict[int, dict[str, tuple[int, Decimal]]]:
    """Call with sheets that were returned after an access check."""
    return repository.totals(session, [sheet.id for sheet in sheets])


def shift_codes(session: Session, actor: Actor) -> dict[int, Shift]:
    return {shift.id: shift for shift in visible_shifts(session, actor)}


def _approval_problem(
    session: Session, actor: Actor, sheet: AttendanceSheet, version: int
) -> str | None:
    if sheet.status != "SUBMITTED":
        return "sheet_moved_on"
    if sheet.version != version:
        return "sheet_changed"
    if sheet.submitted_by == actor.user_id:
        return "own_sheet"
    if repository.has_unmarked(session, sheet):
        return "people_unmarked"
    return "people_left" if repository.stray(session, sheet) else None


def approve(
    session: Session, actor: Actor, chosen: Mapping[int, int], now: datetime
) -> tuple[int, str | None]:
    """Approve sheets, given as id and the version that was on the screen. Returns how many were
    approved and the first problem among the others, which stay as they are."""
    actor.require("area_manager", "admin")
    if not chosen:
        raise AppError("sheets_needed")
    sheets = repository.lock_sheets(session, actor, chosen)
    if len(sheets) != len(chosen):
        raise NotFound("sheet_not_found")
    done, first = 0, None
    for sheet in sheets:
        problem = _approval_problem(session, actor, sheet, chosen[sheet.id])
        if problem:
            first = first or problem
            continue
        sheet.status, sheet.approved_by, sheet.approved_at = "APPROVED", actor.user_id, now
        done += 1
    repository.recount(session, [s.id for s in sheets if s.status == "APPROVED"])
    session.commit()
    return done, first


def _reason(text: str) -> str:
    text = remove_long_numbers(" ".join(text.split()))[:300]
    if not text:
        raise AppError("reason_missing")
    return text


def send_back(session: Session, actor: Actor, sheet_id: int, version: int, reason: str) -> None:
    actor.require("area_manager", "admin")
    sheets = repository.lock_sheets(session, actor, [sheet_id])
    if not sheets:
        raise NotFound("sheet_not_found")
    [sheet] = sheets
    if sheet.status != "SUBMITTED":
        raise Conflict("sheet_moved_on")
    if sheet.version != version:
        raise Conflict("sheet_changed")
    sheet.note, sheet.status = _reason(reason), "SENT_BACK"
    session.commit()


# --- one worker's day


@dataclass(frozen=True)
class Day:
    work_date: date
    worker_id: int
    industry_id: int
    mark: Attendance | None
    sheet: AttendanceSheet | None
    shift: Shift | None
    corrections: Sequence[AttendanceCorrection]
    dispute: AttendanceDispute | None
    problem: str | None  # why the worker cannot dispute it now


def _in_scope(actor: Actor, sheet: AttendanceSheet, worker_id: int) -> bool:
    return (
        actor.role == "admin"
        or (actor.role == "area_manager" and sheet.area_id in actor.area_ids)
        or (actor.role == "hr" and sheet.industry_id == actor.industry_id)
        or (actor.role == "worker" and worker_id == actor.worker_id)
    )


def _find(
    session: Session, actor: Actor, worker_id: int, work_date: date, lock: bool = False
) -> tuple[Attendance | None, AttendanceSheet | None, int, int]:
    """The mark and its sheet, or neither for a day that nobody entered; then area and industry."""
    found = repository.day(session, worker_id, work_date, lock)
    if found is not None:
        if not _in_scope(actor, found[1], worker_id):
            raise NotFound("day_not_found")
        return (*found, found[1].area_id, found[1].industry_id)
    job = allocation.job_on(session, actor, worker_id, work_date)
    if job is None:
        raise NotFound("day_not_found")
    return None, None, job.area_id, job.industry_id


def _dispute_problem(
    row: Attendance | None, sheet: AttendanceSheet | None, work_date: date, now: datetime
) -> str | None:
    if row is None or sheet is None:
        today = ist_date(now)
        if work_date >= today:
            return "not_approved_yet"
        return "dispute_too_late" if work_date < today - MISSING_WITHIN else None
    if sheet.approved_at is None:
        return "not_approved_yet"
    settled = max(sheet.approved_at, row.corrected_at or sheet.approved_at)
    return "dispute_too_late" if now > settled + DISPUTE_WITHIN else None


def day(session: Session, actor: Actor, worker_id: int, work_date: date, now: datetime) -> Day:
    actor.require("worker", "hr", "area_manager", "admin")
    row, sheet, _, industry_id = _find(session, actor, worker_id, work_date)
    dispute = repository.dispute(session, actor, worker_id, work_date)
    return Day(
        work_date=work_date,
        worker_id=worker_id,
        industry_id=industry_id,
        mark=row,
        sheet=sheet,
        shift=session.get(Shift, sheet.shift_id) if sheet else None,
        corrections=repository.corrections(session, row.id) if row else [],
        dispute=dispute,
        problem="dispute_exists" if dispute else _dispute_problem(row, sheet, work_date, now),
    )


@dataclass(frozen=True)
class MonthDay:
    work_date: date
    mark: Attendance | None
    approved: bool
    dispute: AttendanceDispute | None


@dataclass(frozen=True)
class Month:
    first: date
    days: list[MonthDay]
    worked: Decimal  # approved, with half days as 0.5
    overtime: Decimal


def own_month(session: Session, actor: Actor, first: date, now: datetime) -> Month:
    """A worker's days in a month, latest first, only ever their own. Days of a job that nobody
    entered are listed too, so that a missing one is noticed."""
    actor.require("worker")
    first = first.replace(day=1)
    last = min((first + timedelta(days=31)).replace(day=1) - timedelta(days=1), ist_date(now))
    if actor.worker_id is None or last < first:
        return Month(first, [], Decimal(0), Decimal(0))
    rows = {
        row.work_date: (row, sheet)
        for row, sheet in repository.worker_days(session, actor.worker_id, first, last)
    }
    disputes = repository.own_disputes(session, actor.worker_id, first, last)
    jobs = allocation.jobs_between(session, actor.worker_id, first, last)
    days = []
    count = Counter[str]()
    overtime = Decimal(0)
    for back in range((last - first).days + 1):
        on = last - timedelta(days=back)
        row, sheet = rows.get(on, (None, None))
        employed = any(
            j.start_date <= on and (j.end_date is None or on <= j.end_date) for j in jobs
        )
        if row is None and not employed:
            continue
        approved = sheet is not None and sheet.status == "APPROVED"
        if row is not None and approved:
            count[row.status] += 1
            overtime += row.overtime
        days.append(MonthDay(on, row, approved, disputes.get(on)))
    worked = Decimal(count["PRESENT"]) + Decimal(count["HALF_DAY"]) / 2
    return Month(first, days, worked, overtime)


def days_worked(session: Session, worker_ids: Collection[int], today: date) -> dict[int, int]:
    """Approved days with work, half days included, in the 12 months up to today. For workers whose
    access has been checked. From 180 on, an inter-state migrant is due the journey allowance."""
    return repository.days_worked(session, worker_ids, today - YEAR, today)


# --- for payroll and the dashboards


def daily(
    session: Session, actor: Actor, first: date, last: date
) -> list[tuple[int, date, int, Decimal]]:
    """Industry, day, people due and people who worked, from approved sheets."""
    return repository.daily(session, actor, first, last)


def days_of(session: Session, industry_id: int, first: date, last: date) -> Sequence[PaidDay]:
    """Every entry of an industry between two days, by date."""
    return repository.days_of(session, industry_id, first, last)


def unapproved(session: Session, industry_id: int, first: date, last: date) -> int:
    return repository.unapproved(session, industry_id, first, last)


def open_disputes(session: Session, industry_id: int, first: date, last: date) -> int:
    return repository.open_disputes(session, industry_id, first, last)


# --- corrections and disputes


def approved_shifts(session: Session, actor: Actor, found: Day) -> list[Shift]:
    """Where a missing day can be added."""
    shifts = visible_shifts(session, actor, found.industry_id)
    sheets = repository.sheets_on(session, [s.id for s in shifts], found.work_date)
    return [s for s in shifts if s.id in sheets and sheets[s.id].status == "APPROVED"]


def _correct(
    session: Session,
    actor: Actor,
    worker_id: int,
    work_date: date,
    value: Mark,
    shift_id: int | None,
    reason: str,
    now: datetime,
) -> None:
    row, sheet, area_id, _ = _find(session, actor, worker_id, work_date, lock=True)
    old = Mark(row.status, row.overtime) if row else None
    if old == value:
        raise AppError("nothing_changed")
    if row is None:
        shift = _shift(session, actor, shift_id or 0)
        sheet = repository.sheet(session, shift.id, work_date)
        job = allocation.job_on(session, actor, worker_id, work_date)
        if job is None or job.industry_id != shift.industry_id:
            raise Conflict("not_at_industry")
        if sheet is not None:
            row = Attendance(
                area_id=area_id,
                sheet_id=sheet.id,
                worker_id=worker_id,
                assignment_id=job.id,
                work_date=work_date,
            )
    if row is None or sheet is None or sheet.status != "APPROVED":
        raise Conflict("not_approved_yet")
    row.status, row.overtime, row.corrected_at = value.status, value.overtime, now
    session.add(row)
    session.flush()
    session.add(
        AttendanceCorrection(
            attendance_id=row.id,
            at=now,
            actor_user_id=actor.user_id,
            reason=reason,
            old_status=old.status if old else None,
            old_overtime=old.overtime if old else None,
            status=value.status,
            overtime=value.overtime,
        )
    )
    repository.recount(session, [sheet.id])


def correct(
    session: Session,
    actor: Actor,
    worker_id: int,
    work_date: date,
    value: Mark,
    shift_id: int | None,
    reason: str,
    now: datetime,
) -> None:
    """Change an approved day, or add one that was left out of an approved sheet."""
    actor.require("area_manager", "admin")
    try:
        _correct(session, actor, worker_id, work_date, value, shift_id, _reason(reason), now)
        session.commit()
    except IntegrityError as exc:  # added by someone else at the same moment
        session.rollback()
        raise Conflict("sheet_changed") from exc


def dispute(
    session: Session, actor: Actor, work_date: date, claim: str, note: str, now: datetime
) -> None:
    actor.require("worker")
    if actor.worker_id is None:
        raise Forbidden("enrol_first")
    if repository.dispute(session, actor, actor.worker_id, work_date) is not None:
        return  # a repeated tap changes nothing
    row, sheet, area_id, industry_id = _find(session, actor, actor.worker_id, work_date)
    if problem := _dispute_problem(row, sheet, work_date, now):
        raise Conflict(problem)
    if claim not in CLAIMS or (row is not None and claim == row.status):
        raise AppError("claim_needed")
    session.add(
        AttendanceDispute(
            area_id=area_id,
            industry_id=industry_id,
            worker_id=actor.worker_id,
            work_date=work_date,
            claim=claim,
            note=remove_long_numbers(note.strip()[:1000]),
            created_at=now,
        )
    )
    try:
        session.commit()
    except IntegrityError:  # the same tap, twice at once
        session.rollback()


def disputes(
    session: Session, actor: Actor, answered: bool, page: int
) -> tuple[Sequence[AttendanceDispute], bool]:
    actor.require("area_manager", "admin")
    found = repository.disputes(session, actor, not answered, (page - 1) * PAGE, PAGE + 1)
    return found[:PAGE], len(found) > PAGE


def count_disputes(session: Session, actor: Actor) -> int:
    return repository.count_disputes(session, actor)


def decide(
    session: Session,
    actor: Actor,
    worker_id: int,
    work_date: date,
    value: Mark | None,
    shift_id: int | None,
    reply: str,
    now: datetime,
) -> None:
    """Accept a dispute with the mark that is right, or refuse it (None). The reply goes to the
    worker and is the reason on the correction."""
    actor.require("area_manager", "admin")
    found = repository.dispute(session, actor, worker_id, work_date, lock=True)
    if found is None:
        raise NotFound("day_not_found")
    if found.status != "OPEN":
        raise Conflict("dispute_answered")
    reply = _reason(reply)
    if value is not None:
        _correct(session, actor, worker_id, work_date, value, shift_id, reply, now)
    found.status, found.reply = "ACCEPTED" if value else "REFUSED", reply
    found.decided_by, found.decided_at = actor.user_id, now
    session.commit()


def notify(session: Session, worker_id: int, sms: SmsSender) -> None:
    """A day was corrected or a dispute answered. The message holds no details."""
    text = " ".join(translate(lang, "sms.DAY_CHANGED") for lang in ("hi", "en"))
    for phone in accounts.worker_phones(session, [worker_id]).values():
        sms.send(phone, text)
