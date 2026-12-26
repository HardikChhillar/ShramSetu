from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

CATEGORIES: dict[str, tuple[str, ...]] = {
    "WORK": ("WAGES", "ATTENDANCE", "WORKPLACE", "SAFETY", "HARASSMENT", "OTHER"),
    "STAY": ("ROOM", "WATER", "SAFETY", "HARASSMENT", "OTHER"),
}
ALL_CATEGORIES = tuple(dict.fromkeys(CATEGORIES["WORK"] + CATEGORIES["STAY"]))
PRIVATE_CATEGORIES = ("SAFETY", "HARASSMENT")
STATUSES = ("OPEN", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED")
UNFINISHED = ("OPEN", "ASSIGNED", "IN_PROGRESS")
EVENTS = (
    "CREATED", "ASSIGNED", "STARTED", "RESOLVED", "CLOSED", "REOPENED", "COMMENT", "ESCALATED",
    "SHARED", "UNSHARED", "PRIVATE", "ABOUT",
)  # fmt: skip


class Ticket(Base):
    """A worker's problem at work or where they stay.

    Its history is in TicketEvent, not in the audit log: every admin can read the audit log, and a
    ticket may be about one of them.
    """

    __tablename__ = "ticket"
    __table_args__ = (
        CheckConstraint("kind IN ('WORK', 'STAY')", name="kind"),
        CheckConstraint(f"category IN {ALL_CATEGORIES}", name="category"),
        CheckConstraint(f"status IN {STATUSES}", name="status"),
        CheckConstraint("NOT (private AND shared)", name="private_is_not_shared"),
        CheckConstraint("private OR category NOT IN ('SAFETY', 'HARASSMENT')", name="is_private"),
        CheckConstraint("(status = 'OPEN') = (assigned_to IS NULL)", name="assigned_unless_open"),
        # The phone sends the same key when it retries, so a retry finds the first ticket.
        UniqueConstraint("created_by", "client_key"),
        Index("ix_ticket_area_status_due", "area_id", "status", "due_at"),
        Index(
            "ix_ticket_unfinished_due",
            "due_at",
            postgresql_where=text("status IN ('OPEN', 'ASSIGNED', 'IN_PROGRESS')"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"), index=True)
    industry_id: Mapped[int | None] = mapped_column(ForeignKey("industry.id"), index=True)
    # Where the worker stayed when a STAY ticket was raised.
    stay_id: Mapped[int | None] = mapped_column(ForeignKey("stay.id"), index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    client_key: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(8))
    category: Mapped[str] = mapped_column(String(16))
    details: Mapped[str] = mapped_column(Text)
    photo_key: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(12), default="OPEN")
    # Private: only admins and the worker see it, except the admin it is about.
    private: Mapped[bool]
    about_user_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    # Shared: the industry's HR, or the owner of the room, sees it without the worker's name.
    shared: Mapped[bool] = mapped_column(default=False)
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reopened: Mapped[int] = mapped_column(default=0)


class TicketEvent(Base):
    """Append-only: a database trigger refuses updates and deletes."""

    __tablename__ = "ticket_event"
    __table_args__ = (CheckConstraint(f"kind IN {EVENTS}", name="kind"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("ticket.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    kind: Mapped[str] = mapped_column(String(12))
    text: Mapped[str] = mapped_column(Text)
    for_worker: Mapped[bool]


class TicketDeadline(Base):
    """Hours to resolve a ticket. Changing it affects new and reopened tickets only."""

    __tablename__ = "ticket_deadline"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"category IN {ALL_CATEGORIES}", name="category"),
        CheckConstraint("hours BETWEEN 1 AND 720", name="hours"),
    )
    category: Mapped[str] = mapped_column(String(16), primary_key=True)
    hours: Mapped[int]
