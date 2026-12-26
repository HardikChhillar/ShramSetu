from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

KINDS = ("FACE", "FINGERPRINT")
# What a company chose. SHEET: HR marks people by hand, as for everyone without an entry here.
METHODS = ("SHEET", "FACE", "FINGERPRINT", "BOTH")


class GateSetting(Base):
    __tablename__ = "gate_setting"
    __audited__ = True
    __table_args__ = (CheckConstraint(f"method IN {METHODS}", name="method"),)
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"), primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    method: Mapped[str] = mapped_column(String(12))


class GateDevice(Base):
    """A tablet with a camera, or a computer beside a fingerprint machine. It signs in with a key
    of its own, can only add punches at this one industry, and never opens a page with records."""

    __tablename__ = "gate_device"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"kind IN {KINDS}", name="kind"),
        Index("ix_gate_device_industry", "industry_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"))
    kind: Mapped[str] = mapped_column(String(12))
    name: Mapped[str] = mapped_column(String(60))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GateRefusal(Base):
    """A punch that did not count, so that nobody silently loses a day. Kept for 90 days."""

    __tablename__ = "gate_refusal"
    __table_args__ = (UniqueConstraint("device_id", "number", "at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("gate_device.id"))
    number: Mapped[int]
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(40))


class FaceProfile(Base):
    """Numbers made from a worker's face, only with their separate agreement. The photo itself is
    not kept. Not audited automatically, because the numbers must never reach the audit log."""

    __tablename__ = "face_profile"
    __table_args__ = (
        CheckConstraint("octet_length(vector) = 512", name="vector"),
        Index("ix_face_profile_area", "area_id"),
    )
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"), primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    vector: Mapped[bytes] = mapped_column(LargeBinary)
    model: Mapped[str] = mapped_column(String(20))
    notice: Mapped[str] = mapped_column(String(20))  # version of the text the worker agreed to
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
