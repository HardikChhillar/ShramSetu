from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

STATUSES = ("SENT", "PASSED", "NOT_YET")


class SkillCheck(Base):
    """A worker's answers about their trade. The points only help; a person decides.

    Not audited automatically: the audit log can never be deleted, and the answers must be."""

    __tablename__ = "skill_check"
    __table_args__ = (
        CheckConstraint(f"status IN {STATUSES}", name="status"),
        CheckConstraint("points BETWEEN 0 AND out_of", name="points"),
        CheckConstraint("(status = 'SENT') = (decided_by IS NULL)", name="decided"),
        Index(
            "uq_skill_check_open",
            "worker_id",
            unique=True,
            postgresql_where=text("status = 'SENT'"),
        ),
        Index("ix_skill_check_worker", "worker_id"),
        Index("ix_skill_check_area", "area_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    skill: Mapped[str] = mapped_column(String(40))
    questions: Mapped[int]  # version
    answers: Mapped[dict[str, str]] = mapped_column(JSONB)
    points: Mapped[int]
    out_of: Mapped[int]
    status: Mapped[str] = mapped_column(String(8), default="SENT")
    note: Mapped[str | None] = mapped_column(String(300))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
