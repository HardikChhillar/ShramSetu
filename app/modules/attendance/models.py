from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Shift(Base):
    __tablename__ = "shift"
    __audited__ = True
    __table_args__ = (UniqueConstraint("industry_id", "code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"), index=True)
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"))
    code: Mapped[str] = mapped_column(String(8))
    start_time: Mapped[time]  # IST wall clock
    end_time: Mapped[time]  # IST wall clock; not after start_time means next day


class RosterEntry(Base):
    """One worker planned on one shift for one IST work date."""

    __tablename__ = "roster_entry"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("worker_id", "work_date"),
        CheckConstraint("ends_at > starts_at", name="window"),
        # Overlapping shifts for one worker are impossible, even with two users saving at once.
        ExcludeConstraint(
            ("worker_id", "="),
            (text("tstzrange(starts_at, ends_at)"), "&&"),
            name="no_overlap",
            using="gist",
        ),
        Index("ix_roster_entry_shift_date", "shift_id", "work_date"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"), index=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    shift_id: Mapped[int] = mapped_column(ForeignKey("shift.id"))
    work_date: Mapped[date]
    # Copied from the shift, so changing shift timings later does not rewrite history.
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    moved_from_shift_id: Mapped[int | None] = mapped_column(ForeignKey("shift.id"))
    moved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Copied from the punches by a database trigger. Boards read these, because the punch table
    # grows by millions of rows a month.
    in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Punch(Base):
    __tablename__ = "punch"
    __table_args__ = (
        UniqueConstraint("roster_entry_id", "kind"),
        CheckConstraint("kind IN ('IN', 'OUT')", name="kind"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    roster_entry_id: Mapped[int] = mapped_column(ForeignKey("roster_entry.id"))
    kind: Mapped[str] = mapped_column(String(3))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The tablet or machine it came from; empty for sample data.
    device_id: Mapped[int | None] = mapped_column(ForeignKey("gate_device.id"))


MARKS = ("PRESENT", "HALF_DAY", "ABSENT", "PAID_LEAVE", "WEEKLY_OFF", "HOLIDAY")
WORKED = ("PRESENT", "HALF_DAY")
SHEET_STATUSES = ("SUBMITTED", "SENT_BACK", "APPROVED")
CLAIMS = (*MARKS, "OVERTIME")
MARK_RULES = {
    "status": f"status IN {MARKS}",
    "overtime": "overtime BETWEEN 0 AND 12",
    "overtime_worked": "overtime = 0 OR status IN ('PRESENT', 'HALF_DAY')",
}


class AttendanceSheet(Base):
    """One shift on one IST date, sent by the industry and approved by our staff."""

    __tablename__ = "attendance_sheet"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("shift_id", "work_date"),
        CheckConstraint(f"status IN {SHEET_STATUSES}", name="status"),
        CheckConstraint(
            "(status = 'APPROVED') = (approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="approved",
        ),
        CheckConstraint("approved_by <> submitted_by", name="two_people"),
        Index("ix_attendance_sheet_status", "status", "area_id", "work_date"),
        Index("ix_attendance_sheet_industry", "industry_id", "work_date"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"))
    shift_id: Mapped[int] = mapped_column(ForeignKey("shift.id"))
    work_date: Mapped[date]
    status: Mapped[str] = mapped_column(String(10))
    # Grows with every change, so that nobody approves something they have not seen.
    version: Mapped[int] = mapped_column(default=0)
    note: Mapped[str | None] = mapped_column(String(300))
    submitted_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Totals for the dashboards, set on approval and on every correction. Due: present, half day or
    # absent. A half day counts as half worked.
    people_due: Mapped[int] = mapped_column(default=0, server_default="0")
    people_worked: Mapped[Decimal] = mapped_column(
        Numeric(6, 1), default=Decimal(0), server_default="0"
    )


class Attendance(Base):
    """One worker on one day. After approval it changes only together with an AttendanceCorrection.

    Not in the audit log, which would double millions of rows: the sheet says who sent and approved
    it, and corrections keep the old values.
    """

    __tablename__ = "attendance"
    __table_args__ = (
        # Also finds a worker's days, and stops two industries claiming the same day.
        UniqueConstraint("worker_id", "work_date"),
        *(CheckConstraint(rule, name=name) for name, rule in MARK_RULES.items()),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    sheet_id: Mapped[int] = mapped_column(ForeignKey("attendance_sheet.id"), index=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    assignment_id: Mapped[int] = mapped_column(ForeignKey("assignment.id"), index=True)
    work_date: Mapped[date]
    status: Mapped[str] = mapped_column(String(10))
    overtime: Mapped[Decimal] = mapped_column(Numeric(4, 2))  # hours
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AttendanceCorrection(Base):
    """Append-only: a database trigger refuses updates and deletes."""

    __tablename__ = "attendance_correction"
    __table_args__ = (
        *(CheckConstraint(rule, name=name) for name, rule in MARK_RULES.items()),
        CheckConstraint("reason <> ''", name="reason"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    attendance_id: Mapped[int] = mapped_column(ForeignKey("attendance.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_user_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    reason: Mapped[str] = mapped_column(String(300))
    # Empty when the day was missing and has been added.
    old_status: Mapped[str | None] = mapped_column(String(10))
    old_overtime: Mapped[Decimal | None] = mapped_column(Numeric(4, 2))
    status: Mapped[str] = mapped_column(String(10))
    overtime: Mapped[Decimal] = mapped_column(Numeric(4, 2))


class AttendanceDispute(Base):
    """A worker says that a day is wrong or missing. Once per day; after that, a ticket."""

    __tablename__ = "attendance_dispute"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("worker_id", "work_date"),
        CheckConstraint(f"claim IN {CLAIMS}", name="claim"),
        CheckConstraint("status IN ('OPEN', 'ACCEPTED', 'REFUSED')", name="status"),
        CheckConstraint("(status = 'OPEN') = (decided_by IS NULL)", name="decided"),
        Index("ix_attendance_dispute_area_status", "area_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"))
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    work_date: Mapped[date]
    claim: Mapped[str] = mapped_column(String(10))
    note: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(8), default="OPEN")
    reply: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
