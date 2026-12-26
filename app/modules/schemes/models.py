from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

STATUSES = ("UNVERIFIED", "VERIFIED", "STOPPED")
# Questions a scheme may need, with the answer that fits. The answers are never stored.
ASKS = {"BANK": True, "TAX": False, "RATION": True, "JAN_AADHAAR": True, "FAMILY_ID": True}


class Scheme(Base):
    """A government scheme. Workers see it only while VERIFIED, and only as "may be eligible".
    An empty rule means that it does not matter."""

    __tablename__ = "scheme"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"status IN {STATUSES}", name="status"),
        CheckConstraint("(status = 'VERIFIED') <= (checked_at IS NOT NULL)", name="checked"),
        CheckConstraint("(checked_by IS NULL) = (checked_at IS NULL)", name="checker"),
        CheckConstraint("max_age >= min_age", name="ages"),
        CheckConstraint("max_wage > 0", name="max_wage"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    name_en: Mapped[str] = mapped_column(String(120))
    name_hi: Mapped[str] = mapped_column(String(120))
    help_en: Mapped[str] = mapped_column(String(600))
    help_hi: Mapped[str] = mapped_column(String(600))
    papers_en: Mapped[str] = mapped_column(String(600))  # one per line
    papers_hi: Mapped[str] = mapped_column(String(600))
    source_url: Mapped[str] = mapped_column(String(500))
    min_age: Mapped[int | None]
    max_age: Mapped[int | None]
    max_wage: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    home_states: Mapped[list[str]] = mapped_column(ARRAY(String(60)), default=list)
    work_states: Mapped[list[str]] = mapped_column(ARRAY(String(60)), default=list)
    skills: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list)
    asks: Mapped[list[str]] = mapped_column(ARRAY(String(16)), default=list)
    status: Mapped[str] = mapped_column(String(10), default="UNVERIFIED")
    version: Mapped[int] = mapped_column(default=1)  # grows with every change
    checked_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


Index("uq_scheme_name", func.lower(Scheme.name_en), unique=True)
