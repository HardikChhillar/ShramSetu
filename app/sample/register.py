"""A month of approved attendance for the demo industry, two sheets to approve and one dispute."""

import random
from datetime import datetime, time, timedelta

from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session

from app.core.clock import IST, ist_date, shift_window
from app.core.permissions import Actor
from app.modules.allocation.models import Assignment
from app.modules.attendance import register
from app.modules.attendance.models import Attendance, AttendanceSheet, Shift
from app.modules.attendance.register_repository import recount
from app.modules.auth.models import User
from app.modules.workers.models import Worker
from app.sample.data import SHIFT_MIX

DAYS = 31


def seed_register(session: Session, now: datetime) -> None:
    if session.scalar(select(AttendanceSheet.id).limit(1)) is not None:
        return
    users = {u.role: u for u in session.scalars(select(User).where(User.is_sample))}
    industry_id = users["hr"].industry_id
    shifts = {
        s.code: s for s in session.scalars(select(Shift).where(Shift.industry_id == industry_id))
    }
    people = session.execute(
        select(Assignment.id, Assignment.worker_id)
        .join(Worker, Worker.id == Assignment.worker_id)
        .where(Assignment.industry_id == industry_id, Worker.code.startswith("SAMPLE-W"))
        .order_by(Worker.code)
    ).all()
    today, me = ist_date(now), users["worker"].worker_id
    # The demo worker was marked absent on a working day not long ago, and says otherwise.
    wrong = next(d for n in (3, 4) if (d := today - timedelta(days=n)).weekday() != 0)
    rng = random.Random("shramsetu-register")
    for back in range(DAYS, 1, -1):
        day = today - timedelta(days=back)
        for code, shift in shifts.items():
            sent = datetime.combine(day + timedelta(days=1), time(9), IST)
            sheet_id = session.scalar(
                insert(AttendanceSheet).returning(AttendanceSheet.id),
                {
                    "area_id": shift.area_id,
                    "industry_id": industry_id,
                    "shift_id": shift.id,
                    "work_date": day,
                    "status": "SUBMITTED",
                    "version": 1,
                    "submitted_by": users["hr"].id,
                    "submitted_at": sent,
                },
            )
            rows = []
            for position, (assignment_id, worker_id) in enumerate(people):
                if SHIFT_MIX[position % 10] != code or day.weekday() == position % 7:
                    continue
                status = rng.choices(
                    ("PRESENT", "ABSENT", "HALF_DAY", "PAID_LEAVE"), (92, 4, 2, 2)
                )[0]
                if worker_id == me and day == wrong:
                    status = "ABSENT"
                extra = 2 if status == "PRESENT" and rng.random() < 0.2 else 0
                rows.append(
                    {
                        "area_id": shift.area_id,
                        "sheet_id": sheet_id,
                        "worker_id": worker_id,
                        "assignment_id": assignment_id,
                        "work_date": day,
                        "status": status,
                        "overtime": extra,
                    }
                )
            if rows:
                session.execute(insert(Attendance), rows)
            session.execute(
                update(AttendanceSheet)
                .where(AttendanceSheet.id == sheet_id)
                .values(
                    status="APPROVED",
                    approved_by=users["area_manager"].id,
                    approved_at=min(sent + timedelta(hours=2), now),
                )
            )
    recount(session, session.scalars(select(AttendanceSheet.id)).all())
    session.commit()
    hr = Actor(users["hr"].id, "HR", "hr", industry_id=industry_id)
    yesterday = today - timedelta(days=1)
    for code in "AB":
        shift = shifts[code]
        if shift_window(yesterday, shift.start_time, shift.end_time)[1] > now:
            continue
        sheet = register.open_sheet(session, hr, shift.id, yesterday, 1, now)
        marks = {
            row.worker.id: row.mark or register.Mark("PRESENT")
            for row in sheet.rows
            if not row.extra
        }
        if marks:
            register.send(session, hr, shift.id, yesterday, marks, now)
    worker = Actor(users["worker"].id, "W", "worker", worker_id=me)
    register.dispute(session, worker, wrong, "PRESENT", "मैं उस दिन काम पर था।", now)
