from datetime import date, datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.permissions import ROLES, Role

ROLE_LIST = ", ".join(f"'{role}'" for role in ROLES)
REQUEST_KINDS = ("ACCESS", "CORRECTION", "DELETION")


class Area(Base):
    __tablename__ = "area"
    __audited__ = True
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    state: Mapped[str] = mapped_column(String(60))


class User(Base):
    __tablename__ = "user_account"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"role IN ({ROLE_LIST})", name="role"),
        CheckConstraint("(role = 'hr') = (industry_id IS NOT NULL)", name="hr_has_industry"),
        CheckConstraint("role = 'worker' OR worker_id IS NULL", name="only_worker_has_worker"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    phone: Mapped[str] = mapped_column(String(16), unique=True)  # +91XXXXXXXXXX
    full_name: Mapped[str] = mapped_column(String(160))
    role: Mapped[Role] = mapped_column(String(20))
    industry_id: Mapped[int | None] = mapped_column(ForeignKey("industry.id"))
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("worker.id"), unique=True)
    is_active: Mapped[bool] = mapped_column(default=True)
    enrolled_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    is_sample: Mapped[bool] = mapped_column(default=False)


class UserArea(Base):
    __tablename__ = "user_area"
    __audited__ = True
    user_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"), primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"), primary_key=True)


class OtpChallenge(Base):
    """One login attempt, tied to the browser that asked for it through `token_hash`."""

    __tablename__ = "otp_challenge"
    __table_args__ = (
        CheckConstraint("purpose IN ('LOGIN', 'ENROL')", name="purpose"),
        Index("ix_otp_challenge_phone_created", "phone", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    phone: Mapped[str] = mapped_column(String(16))
    ip: Mapped[str] = mapped_column(String(64))
    # LOGIN: for the person themselves. ENROL: read out to the staff member in created_by.
    purpose: Mapped[str] = mapped_column(String(8), default="LOGIN")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("worker.id"))
    code_hash: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSession(Base):
    __tablename__ = "user_session"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Consent(Base):
    __tablename__ = "consent"
    __audited__ = True
    __table_args__ = (
        Index(
            "uq_consent_current",
            "user_id",
            "version",
            unique=True,
            postgresql_where=text("withdrawn_at IS NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    version: Mapped[str] = mapped_column(String(32))
    language: Mapped[str] = mapped_column(String(2))
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    assisted_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DataRequest(Base):
    """A person's request about their own data. An admin handles it; nothing is automatic."""

    __tablename__ = "data_request"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"kind IN {REQUEST_KINDS}", name="kind"),
        CheckConstraint("status IN ('OPEN', 'DONE', 'REFUSED')", name="status"),
        Index(
            "uq_data_request_open",
            "user_id",
            "kind",
            unique=True,
            postgresql_where=text("status = 'OPEN'"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    kind: Mapped[str] = mapped_column(String(12))
    details: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(8), default="OPEN")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    reply: Mapped[str | None] = mapped_column(Text)


class Breach(Base):
    __tablename__ = "breach"
    __audited__ = True
    id: Mapped[int] = mapped_column(primary_key=True)
    found_on: Mapped[date]
    description: Mapped[str] = mapped_column(Text)
    people_affected: Mapped[int | None]
    board_informed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    people_informed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
