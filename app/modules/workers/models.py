from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Sequence,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import ist_date, utcnow
from app.core.db import Base

STATUSES = ("PENDING", "VERIFIED", "REJECTED")
IDENTITY_KINDS = ("AADHAAR", "VOTER_ID", "DRIVING_LICENCE", "PAN", "PASSPORT")
code_sequence = Sequence("worker_code_seq", metadata=Base.metadata)


class Worker(Base):
    __tablename__ = "worker"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"status IN {STATUSES}", name="status"),
        CheckConstraint(f"identity_kind IN {IDENTITY_KINDS}", name="identity_kind"),
        # Only ever the last four digits. The full Aadhaar number must not be stored anywhere.
        CheckConstraint("aadhaar_last4 ~ '^[0-9]{4}$'", name="aadhaar_last4"),
        CheckConstraint("is_sample OR date_of_birth IS NOT NULL", name="has_birth_date"),
        CheckConstraint("date_of_birth <= enrolled_on - interval '18 years'", name="adult"),
        Index("ix_worker_area_status", "area_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    code: Mapped[str] = mapped_column(String(32), unique=True)
    full_name: Mapped[str] = mapped_column(String(160))
    date_of_birth: Mapped[date | None]
    skill: Mapped[str] = mapped_column(String(40))
    home_state: Mapped[str] = mapped_column(String(60))
    enrolled_on: Mapped[date] = mapped_column(default=lambda: ist_date(utcnow()))
    status: Mapped[str] = mapped_column(String(10), default="PENDING")
    status_reason: Mapped[str | None] = mapped_column(String(300))
    checked_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id", use_alter=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    identity_kind: Mapped[str | None] = mapped_column(String(20))
    aadhaar_last4: Mapped[str | None] = mapped_column(String(4))
    is_sample: Mapped[bool] = mapped_column(default=False)


# Finds the same person enrolled twice.
Index("ix_worker_same_person", Worker.date_of_birth, func.lower(Worker.full_name))


class Document(Base):
    """A private file about a worker. Photos only for now; never identity-card images."""

    __tablename__ = "document"
    __audited__ = True
    __table_args__ = (
        UniqueConstraint("worker_id", "kind"),
        CheckConstraint("kind IN ('PHOTO')", name="kind"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    kind: Mapped[str] = mapped_column(String(20))
    storage_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
