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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

GUESTS = ("ANY", "MEN", "WOMEN")
PROPERTY_STATUSES = ("DRAFT", "WAITING", "VERIFIED", "REFUSED")
STAY_STATUSES = ("REQUESTED", "CONFIRMED", "STAYING", "ENDED", "REFUSED", "CANCELLED")
HOLDS_BED = ("CONFIRMED", "STAYING", "ENDED")
LIVE = ("CONFIRMED", "STAYING")
Money = Numeric(10, 2)


class Property(Base):
    """A PG or house. Workers see it only while VERIFIED."""

    __tablename__ = "property"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"status IN {PROPERTY_STATUSES}", name="status"),
        CheckConstraint(f"guests IN {GUESTS}", name="guests"),
        CheckConstraint("(status = 'VERIFIED') <= (checked_by IS NOT NULL)", name="checked"),
        Index("ix_property_area_status", "area_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    owner_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(300))
    guests: Mapped[str] = mapped_column(String(8))
    notes: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(10), default="DRAFT")
    status_reason: Mapped[str | None] = mapped_column(String(300))
    version: Mapped[int] = mapped_column(default=1)  # grows with every change that needs a check
    checked_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


Index("uq_property_owner_name", Property.owner_id, func.lower(Property.name), unique=True)


class PropertyPhoto(Base):
    __tablename__ = "property_photo"
    __audited__ = True
    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id"), index=True)
    storage_key: Mapped[str] = mapped_column(String(200))


class Room(Base):
    """Rent and deposit are per bed. Workers pay the owner; we only show and record them."""

    __tablename__ = "room"
    __audited__ = True
    __table_args__ = (
        CheckConstraint("rent > 0", name="rent"),
        CheckConstraint("deposit >= 0", name="deposit"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id"))
    name: Mapped[str] = mapped_column(String(40))
    rent: Mapped[Decimal] = mapped_column(Money)
    deposit: Mapped[Decimal] = mapped_column(Money)
    checked: Mapped[bool] = mapped_column(default=False)  # seen by our staff


Index("uq_room_property_name", Room.property_id, func.lower(Room.name), unique=True)


class Bed(Base):
    __tablename__ = "bed"
    __table_args__ = (
        UniqueConstraint("room_id", "number"),
        CheckConstraint("number > 0", name="number"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("room.id"))
    number: Mapped[int]
    closed: Mapped[bool] = mapped_column(default=False)


class Stay(Base):
    """From a worker's request to the day they leave. `end_date` is the day of leaving, so someone
    else can move in on it. Two people can never hold one bed, nor one person two beds."""

    __tablename__ = "stay"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"status IN {STAY_STATUSES}", name="status"),
        CheckConstraint(f"status NOT IN {HOLDS_BED} OR bed_id IS NOT NULL", name="bed"),
        CheckConstraint("end_date >= start_date", name="period"),
        CheckConstraint("status <> 'ENDED' OR end_date IS NOT NULL", name="ended"),
        ExcludeConstraint(
            ("bed_id", "="),
            (text("daterange(start_date, end_date)"), "&&"),
            name="one_guest",
            using="gist",
            where=text(f"status IN {HOLDS_BED}"),
        ),
        ExcludeConstraint(
            ("worker_id", "="),
            (text("daterange(start_date, end_date)"), "&&"),
            name="one_bed",
            using="gist",
            where=text(f"status IN {HOLDS_BED}"),
        ),
        # Someone who stays longer than planned must leave before the next one arrives.
        Index("uq_stay_bed_now", "bed_id", unique=True, postgresql_where=text("status='STAYING'")),
        Index(
            "uq_stay_worker_now", "worker_id", unique=True,
            postgresql_where=text("status='STAYING'"),
        ),
        Index(
            "uq_stay_request", "worker_id", unique=True,
            postgresql_where=text("status='REQUESTED'"),
        ),
        Index("ix_stay_worker_id", "worker_id"),
        Index("ix_stay_property_status", "property_id", "status"),
        Index("ix_stay_area_status", "area_id", "status"),
        Index("ix_stay_room_id", "room_id"),
    )  # fmt: skip
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id"))
    room_id: Mapped[int] = mapped_column(ForeignKey("room.id"))
    bed_id: Mapped[int | None] = mapped_column(ForeignKey("bed.id"))
    worker_id: Mapped[int] = mapped_column(ForeignKey("worker.id"))
    status: Mapped[str] = mapped_column(String(10))
    rent: Mapped[Decimal] = mapped_column(Money)  # as agreed; a later change does not touch it
    deposit: Mapped[Decimal] = mapped_column(Money)
    start_date: Mapped[date]
    end_date: Mapped[date | None]
    reason: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
