from datetime import date, datetime
from decimal import Decimal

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
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

WAGE_CLASSES = ("UNSKILLED", "SEMI_SKILLED", "SKILLED", "HIGHLY_SKILLED")
LIMIT_KINDS = ("EPF", "ESIC", "MIGRANT")
TAX_KINDS = ("GST",)  # on our invoices; nothing to do with wages
RATE_KINDS = ("EPF_WORKER", "EPF_EMPLOYER", "EPF_CHARGES", "ESIC_WORKER", "ESIC_EMPLOYER")
END_REASONS = ("LEFT", "INDUSTRY_ASKED", "WORK_FINISHED", "MISTAKE", "OTHER", "REPLACED")
Money = Numeric(10, 2)


class MinimumWage(Base):
    """Monthly minimum for a state and class from a date, until the next row takes over."""

    __tablename__ = "minimum_wage"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("state", "wage_class", "effective_from"),
        CheckConstraint(f"wage_class IN {WAGE_CLASSES}", name="wage_class"),
        CheckConstraint("monthly > 0", name="monthly"),
        CheckConstraint("(verified_by IS NULL) = (verified_at IS NULL)", name="verified"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(String(60))
    wage_class: Mapped[str] = mapped_column(String(16))
    monthly: Mapped[Decimal] = mapped_column(Money)
    effective_from: Mapped[date]
    source_url: Mapped[str] = mapped_column(String(500))
    # Empty means UNVERIFIED: nobody has compared it with the official notification.
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StatutoryLimit(Base):
    """Monthly wage ceilings for EPF, ESIC and the inter-state migrant definition."""

    __tablename__ = "statutory_limit"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("kind", "effective_from"),
        CheckConstraint(f"kind IN {LIMIT_KINDS}", name="kind"),
        CheckConstraint("monthly > 0", name="monthly"),
        CheckConstraint("(verified_by IS NULL) = (verified_at IS NULL)", name="verified"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    monthly: Mapped[Decimal] = mapped_column(Money)
    effective_from: Mapped[date]
    source_url: Mapped[str] = mapped_column(String(500))
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ContributionRate(Base):
    """EPF and ESIC contributions as a percentage of wages, and GST on invoices. EMPLOYER and
    CHARGES are never taken from the worker."""

    __tablename__ = "contribution_rate"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("kind", "effective_from"),
        CheckConstraint(f"kind IN {RATE_KINDS + TAX_KINDS}", name="kind"),
        CheckConstraint("percent > 0 AND percent <= 25", name="percent"),
        CheckConstraint("(verified_by IS NULL) = (verified_at IS NULL)", name="verified"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(14))
    percent: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    effective_from: Mapped[date]
    source_url: Mapped[str] = mapped_column(String(500))
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Licence(Base):
    """Our contractor licence for a state. A retired one is kept but raises no alerts."""

    __tablename__ = "licence"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("state", "number"),
        CheckConstraint("worker_limit > 0", name="worker_limit"),
        CheckConstraint("valid_to >= valid_from", name="period"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(String(60))
    number: Mapped[str] = mapped_column(String(80))
    worker_limit: Mapped[int]
    valid_from: Mapped[date]
    valid_to: Mapped[date]
    retired: Mapped[bool] = mapped_column(default=False)


class Assignment(Base):
    """One worker deployed at one industry. `end_date` is the last day; empty means open-ended."""

    __tablename__ = "assignment"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"wage_class IN {WAGE_CLASSES}", name="wage_class"),
        CheckConstraint("end_date >= start_date", name="period"),
        CheckConstraint(f"end_reason IN {END_REASONS}", name="end_reason"),
        # A worker has one job at a time, even with two managers saving at once.
        ExcludeConstraint(
            ("worker_id", "="),
            (text("daterange(start_date, end_date, '[]')"), "&&"),
            name="one_job",
            using="gist",
            where=text("NOT cancelled"),
        ),
        Index("ix_assignment_area_industry", "area_id", "industry_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"), index=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"), index=True)
    # Empty for people who were already at work and came in through the bulk import.
    demand_line_id: Mapped[int | None] = mapped_column(ForeignKey("demand_line.id"), index=True)
    skill: Mapped[str] = mapped_column(String(40))
    wage_class: Mapped[str] = mapped_column(String(16))
    start_date: Mapped[date]
    end_date: Mapped[date | None]
    end_reason: Mapped[str | None] = mapped_column(String(16))
    # Never started. Kept for the record, ignored everywhere else.
    cancelled: Mapped[bool] = mapped_column(default=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AssignmentWage(Base):
    """What an assignment pays per month from a date. Rows are added, never changed."""

    __tablename__ = "assignment_wage"
    __audited__ = True
    __table_args__ = (CheckConstraint("monthly > 0", name="monthly"),)
    assignment_id: Mapped[int] = mapped_column(ForeignKey("assignment.id"), primary_key=True)
    from_date: Mapped[date] = mapped_column(primary_key=True)
    monthly: Mapped[Decimal] = mapped_column(Money)
    # The row it was compared with.
    minimum_wage_id: Mapped[int] = mapped_column(ForeignKey("minimum_wage.id"), index=True)
