from datetime import date, datetime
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
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.allocation.models import WAGE_CLASSES

STATUSES = (
    "DRAFT", "SUBMITTED", "ACCEPTED", "PARTLY_FILLED", "FILLED", "CLOSED", "CANCELLED",
)  # fmt: skip
FILLING = ("ACCEPTED", "PARTLY_FILLED")
UNFINISHED = ("DRAFT", "SUBMITTED", *FILLING)
# OSH Code s.57: when contract labour may do an industry's core work.
CORE_REASONS = ("CUSTOMARY", "PART_TIME", "SURGE")


class Demand(Base):
    """An industry's request for workers, or for one person to replace someone."""

    __tablename__ = "demand"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"status IN {STATUSES}", name="status"),
        CheckConstraint(f"core_reason IN {CORE_REASONS}", name="core_reason"),
        CheckConstraint("end_date >= start_date", name="period"),
        CheckConstraint(
            "NOT core_activity OR (core_reason IS NOT NULL AND core_note <> '')",
            name="core_documented",
        ),
        CheckConstraint("core_reason <> 'SURGE' OR end_date IS NOT NULL", name="surge_ends"),
        # The page sends the same key when it is sent twice.
        UniqueConstraint("created_by", "client_key"),
        Index("ix_demand_area_status", "area_id", "status"),
        Index(
            "uq_demand_one_replacement",
            "replaces_assignment_id",
            unique=True,
            postgresql_where=text("status <> 'CANCELLED'"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    status_reason: Mapped[str | None] = mapped_column(String(300))
    start_date: Mapped[date]
    end_date: Mapped[date | None]
    note: Mapped[str] = mapped_column(Text, default="")
    core_activity: Mapped[bool]
    core_reason: Mapped[str | None] = mapped_column(String(12))
    core_note: Mapped[str] = mapped_column(Text, default="")
    replaces_assignment_id: Mapped[int | None] = mapped_column(
        ForeignKey("assignment.id", use_alter=True)
    )
    client_key: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DemandLine(Base):
    __tablename__ = "demand_line"
    __audited__ = True
    __table_args__ = (
        CheckConstraint("quantity BETWEEN 1 AND 2000", name="quantity"),
        # Too many people on a line is impossible, even with two managers saving at once.
        CheckConstraint("filled BETWEEN 0 AND quantity", name="filled"),
        CheckConstraint("monthly_wage > 0", name="monthly_wage"),
        CheckConstraint(f"wage_class IN {WAGE_CLASSES}", name="wage_class"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    demand_id: Mapped[int] = mapped_column(ForeignKey("demand.id"), index=True)
    skill: Mapped[str] = mapped_column(String(40))
    # Set from the skill; our staff may correct it before accepting.
    wage_class: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[int]
    monthly_wage: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    filled: Mapped[int] = mapped_column(default=0)
