"""Completes last month's attendance for the demo industry and adds invented bank details, so that
its wages can be calculated. Every account number and IFSC here is fake."""

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.modules.allocation import service as allocation
from app.modules.attendance import register
from app.modules.attendance.models import Attendance, AttendanceSheet, Shift
from app.modules.attendance.register_repository import recount
from app.modules.auth.models import User
from app.modules.payroll.calculation import last_day, month_days
from app.modules.payroll.models import BankAccount
from app.modules.payroll.service import last_month
from app.modules.workers import service as workers


def fill_blanks(session: Session, industry_id: int, month: date, users: Mapping[Any, User]) -> None:
    shift = session.scalars(
        select(Shift).where(Shift.industry_id == industry_id, Shift.code == "A")
    ).one()
    end = last_day(month)
    entered = {
        (d.worker_id, d.work_date) for d in register.days_of(session, industry_id, month, end)
    }
    jobs = allocation.at_industry(session, industry_id, month, end)
    sheets = {
        s.work_date: s
        for s in session.scalars(
            select(AttendanceSheet).where(
                AttendanceSheet.shift_id == shift.id,
                AttendanceSheet.work_date.between(month, end),
            )
        )
    }
    for day in month_days(month):
        rows = [
            {
                "area_id": job.area_id,
                "worker_id": job.worker_id,
                "assignment_id": job.id,
                "work_date": day,
                "status": "WEEKLY_OFF" if day.weekday() == job.worker_id // 12 % 7 else "PRESENT",
                "overtime": 0,
            }
            for job in jobs
            if (job.worker_id, day) not in entered
            and job.start_date <= day
            and (job.end_date is None or day <= job.end_date)
        ]
        if not rows:
            continue
        sent = datetime.combine(day + timedelta(days=1), shift.start_time).astimezone()
        sheet = sheets.get(day)
        if sheet is None:
            sheet = AttendanceSheet(
                area_id=shift.area_id,
                industry_id=industry_id,
                shift_id=shift.id,
                work_date=day,
                status="SUBMITTED",
                version=1,
                submitted_by=users["hr"].id,
                submitted_at=sent,
            )
            session.add(sheet)
            session.flush()
        # Days on a sheet that is already approved must look like a correction.
        late = sent if sheet.status == "APPROVED" else None
        session.execute(
            insert(Attendance), [{**r, "sheet_id": sheet.id, "corrected_at": late} for r in rows]
        )
        if sheet.status != "APPROVED":
            sheet.status = "APPROVED"
            sheet.approved_by, sheet.approved_at = users["area_manager"].id, sent
        recount(session, [sheet.id])


def seed_pay(session: Session, now: datetime) -> None:
    if session.scalar(select(BankAccount.id).limit(1)) is not None:
        return
    users = {u.role: u for u in session.scalars(select(User).where(User.is_sample))}
    industry_id = users["hr"].industry_id
    if industry_id is None:
        return
    month = last_month(ist_date(now))
    fill_blanks(session, industry_id, month, users)
    jobs = allocation.at_industry(session, industry_id, month, last_day(month))
    people = workers.get_many(session, [job.worker_id for job in jobs])
    session.add_all(
        BankAccount(
            worker_id=worker.id,
            area_id=worker.area_id,
            holder_name=worker.full_name,
            account_number=f"0000{worker.id:08}",
            ifsc="TEST0000001",
            status="WAITING" if n < 3 else "CHECKED",
            added_by=users["area_manager"].id,
            added_at=now,
            checked_by=None if n < 3 else users["payroll"].id,
            checked_at=None if n < 3 else now,
        )
        for n, worker in enumerate(sorted(people.values(), key=lambda w: w.id, reverse=True))
        if n != 3
    )
    session.commit()
