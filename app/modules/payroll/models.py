from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

RUN_STATUSES = ("DRAFT", "SUBMITTED", "APPROVED")
# Only what Code on Wages s.18 allows and we need. Never add a fee, rent or a penalty here.
DEDUCTION_KINDS = ("ADVANCE", "INCOME_TAX", "COURT_ORDER")
BANK_STATUSES = ("WAITING", "CHECKED", "REFUSED")
Money = Numeric(12, 2)
Days = Numeric(4, 1)


class WageRun(Base):
    """The wages of one industry for one month. APPROVED locks it: database triggers refuse any
    change to the run, its payslips, deductions and adjustments."""

    __tablename__ = "wage_run"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("industry_id", "month"),
        CheckConstraint("extract(day FROM month) = 1", name="month"),
        CheckConstraint(f"status IN {RUN_STATUSES}", name="status"),
        CheckConstraint("(status = 'DRAFT') = (submitted_by IS NULL)", name="submitted"),
        CheckConstraint("(status = 'APPROVED') = (approved_by IS NOT NULL)", name="approved"),
        CheckConstraint("approved_by <> submitted_by", name="two_people"),
        Index("ix_wage_run_month", "month", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"))
    month: Mapped[date]
    status: Mapped[str] = mapped_column(String(10), default="DRAFT")
    version: Mapped[int] = mapped_column(default=0)  # grows with every calculation
    problems: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    blocked: Mapped[bool] = mapped_column(default=True)
    note: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    calculated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WagesSent(Base):
    """The day the wages of a locked run went to the bank. Apart from the run, which cannot change.
    Typed in by our staff; the bank does not tell us about each person."""

    __tablename__ = "wages_sent"
    __audited__ = True
    run_id: Mapped[int] = mapped_column(ForeignKey("wage_run.id"), primary_key=True)
    sent_on: Mapped[date]
    marked_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    marked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Payslip(Base):
    __tablename__ = "payslip"
    __table_args__ = (
        CheckConstraint("gross = basic + overtime_pay + arrears", name="gross"),
        CheckConstraint("net = gross - epf - esic - recovered - other", name="net"),
        CheckConstraint("2 * (epf + esic + recovered + other) <= gross", name="half"),
        CheckConstraint(
            "least(basic, overtime_pay, arrears, epf, esic, recovered, other) >= 0",
            name="not_negative",
        ),
        Index("ix_payslip_worker_id", "worker_id"),
    )
    run_id: Mapped[int] = mapped_column(ForeignKey("wage_run.id"), primary_key=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"), primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    monthly: Mapped[Decimal] = mapped_column(Money)  # the wage rate at the end of the month
    present: Mapped[int]
    half_days: Mapped[int]
    paid_leave: Mapped[int]
    holidays: Mapped[int]
    weekly_offs: Mapped[int]
    absent: Mapped[int]
    paid_days: Mapped[Decimal] = mapped_column(Days)
    overtime_hours: Mapped[Decimal] = mapped_column(Numeric(5, 1))
    basic: Mapped[Decimal] = mapped_column(Money)
    overtime_pay: Mapped[Decimal] = mapped_column(Money)
    arrears: Mapped[Decimal] = mapped_column(Money)
    gross: Mapped[Decimal] = mapped_column(Money)
    epf: Mapped[Decimal] = mapped_column(Money)
    esic: Mapped[Decimal] = mapped_column(Money)
    recovered: Mapped[Decimal] = mapped_column(Money)  # paid too much in an earlier month
    other: Mapped[Decimal] = mapped_column(Money)
    net: Mapped[Decimal] = mapped_column(Money)
    # What the industry pays on top; never taken from the worker.
    employer_epf: Mapped[Decimal] = mapped_column(Money)
    employer_esic: Mapped[Decimal] = mapped_column(Money)


class Adjustment(Base):
    """What a payslip adds or takes back for an earlier, locked month."""

    __tablename__ = "wage_adjustment"
    run_id: Mapped[int] = mapped_column(ForeignKey("wage_run.id"), primary_key=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"), primary_key=True)
    month: Mapped[date] = mapped_column(primary_key=True)
    basic: Mapped[Decimal] = mapped_column(Money)
    overtime: Mapped[Decimal] = mapped_column(Money)


class Deduction(Base):
    __tablename__ = "wage_deduction"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("run_id", "worker_id", "kind"),
        CheckConstraint(f"kind IN {DEDUCTION_KINDS}", name="kind"),
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint("note <> ''", name="note"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("wage_run.id"))
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    kind: Mapped[str] = mapped_column(String(12))
    amount: Mapped[Decimal] = mapped_column(Money)
    note: Mapped[str] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))


class BankAccount(Base):
    """Where a worker is paid. The latest CHECKED row counts. A second person must check it."""

    __tablename__ = "bank_account"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"status IN {BANK_STATUSES}", name="status"),
        CheckConstraint("account_number ~ '^[0-9]{9,18}$'", name="account_number"),
        CheckConstraint("ifsc ~ '^[A-Z]{4}0[A-Z0-9]{6}$'", name="ifsc"),
        CheckConstraint("(status = 'CHECKED') <= (checked_by IS NOT NULL)", name="checked"),
        CheckConstraint("status <> 'CHECKED' OR checked_by <> added_by", name="two_people"),
        Index("ix_bank_account_worker", "worker_id", "status"),
        Index("ix_bank_account_number", "account_number"),
        Index(
            "uq_bank_account_waiting",
            "worker_id",
            unique=True,
            postgresql_where=text("status = 'WAITING'"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    holder_name: Mapped[str] = mapped_column(String(160))
    account_number: Mapped[str] = mapped_column(String(18))
    ifsc: Mapped[str] = mapped_column(String(11))
    status: Mapped[str] = mapped_column(String(8), default="WAITING")
    added_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    checked_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
