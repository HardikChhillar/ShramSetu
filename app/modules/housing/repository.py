from collections.abc import Collection, Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.auth.models import User
from app.modules.housing.models import LIVE, Bed, Property, PropertyPhoto, Room, Stay


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Properties someone may manage. Workers find theirs through `offered`."""
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [Property.area_id.in_(actor.area_ids)]
    if actor.role == "owner":
        return [Property.owner_id == actor.user_id]
    return [false()]


def visible_stays(actor: Actor) -> list[ColumnElement[bool]]:
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [Stay.area_id.in_(actor.area_ids)]
    if actor.role == "owner":
        own = select(Property.id).where(Property.owner_id == actor.user_id)
        return [Stay.property_id.in_(own)]
    if actor.role == "worker" and actor.worker_id is not None:
        return [Stay.worker_id == actor.worker_id]
    return [false()]


def offered(area_id: int) -> list[ColumnElement[bool]]:
    """What workers of an area may see."""
    active = select(User.id).where(User.is_active, User.role == "owner")
    return [
        Property.area_id == area_id,
        Property.status == "VERIFIED",
        Property.owner_id.in_(active),
    ]


def _holds(day: date, today: date) -> ColumnElement[bool]:
    """Whether a live stay needs its bed on a day or later. Someone past their leaving date is
    still there."""
    return or_(
        Stay.end_date.is_(None),
        Stay.end_date > day,
        and_(Stay.status == "STAYING", Stay.end_date < today),
    )


def busy(day: date, today: date) -> ColumnElement[bool]:
    """Whether a bed is held on a day or later."""
    return exists().where(Stay.bed_id == Bed.id, Stay.status.in_(LIVE), _holds(day, today))


# --- properties


def get(session: Session, actor: Actor, property_id: int, lock: bool = False) -> Property | None:
    query = select(Property).where(Property.id == property_id, *visible(actor))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def get_offered(session: Session, area_id: int, property_id: int) -> Property | None:
    return session.scalar(select(Property).where(Property.id == property_id, *offered(area_id)))


def needs_check() -> ColumnElement[bool]:
    new_room = exists().where(Room.property_id == Property.id, ~Room.checked)
    return or_(Property.status == "WAITING", and_(Property.status == "VERIFIED", new_room))


def search(
    session: Session, actor: Actor, to_check: bool, text: str, offset: int, limit: int
) -> Sequence[Property]:
    query = select(Property).where(*visible(actor)).order_by(Property.name, Property.id)
    if to_check:
        query = query.where(needs_check())
    if text:
        query = query.where(
            or_(
                Property.name.icontains(text, autoescape=True),
                Property.address.icontains(text, autoescape=True),
            )
        )
    return session.scalars(query.offset(offset).limit(limit)).all()


def count_to_check(session: Session, actor: Actor) -> int:
    query = select(func.count(Property.id)).where(needs_check(), *visible(actor))
    return session.scalar(query) or 0


def offers(
    session: Session,
    area_id: int,
    day: date,
    today: date,
    max_rent: Decimal | None,
    guests: str,
    offset: int,
    limit: int,
) -> list[tuple[Property, Decimal, int]]:
    """Properties with a free bed, their lowest rent and free beds. Cheapest first."""
    # All held beds of the area at once; looking up each bed is four times slower.
    held = select(Stay.bed_id).where(
        Stay.area_id == area_id,
        Stay.status.in_(LIVE),
        Stay.bed_id.is_not(None),
        _holds(day, today),
    )
    free = (
        select(
            Room.property_id, func.min(Room.rent).label("rent"), func.count(Bed.id).label("beds")
        )
        .join(Bed, Bed.room_id == Room.id)
        .where(
            Room.checked,
            ~Bed.closed,
            Bed.id.not_in(held),
            Room.property_id.in_(select(Property.id).where(*offered(area_id))),
        )
        .group_by(Room.property_id)
    )
    if max_rent is not None:
        free = free.where(Room.rent <= max_rent)
    found = free.subquery()
    query = (
        select(Property, found.c.rent, found.c.beds)
        .join(found, found.c.property_id == Property.id)
        .order_by(found.c.rent, Property.id)
        .offset(offset)
        .limit(limit)
    )
    if guests:
        query = query.where(Property.guests.in_(["ANY", guests]))
    return list(session.execute(query).tuples())


def rooms(
    session: Session, property_id: int, day: date, today: date, checked_only: bool = False
) -> list[tuple[Room, int, int]]:
    """Rooms with their open beds and how many of those are free."""
    query = (
        select(Room, func.count(Bed.id), func.count(Bed.id).filter(~busy(day, today)))
        .outerjoin(Bed, and_(Bed.room_id == Room.id, ~Bed.closed))
        .where(Room.property_id == property_id)
        .group_by(Room.id)
        .order_by(Room.name, Room.id)
    )
    if checked_only:
        query = query.where(Room.checked)
    return list(session.execute(query).tuples())


def bed_totals(
    session: Session, property_ids: Collection[int], today: date
) -> dict[int, tuple[int, int]]:
    rows = session.execute(
        select(Room.property_id, func.count(Bed.id), func.count(Bed.id).filter(~busy(today, today)))
        .join(Bed, Bed.room_id == Room.id)
        .where(Room.property_id.in_(property_ids), ~Bed.closed)
        .group_by(Room.property_id)
    )
    return {property_id: (beds, free) for property_id, beds, free in rows}


def beds_by_area(session: Session, actor: Actor, today: date) -> dict[int, tuple[int, int]]:
    """Open beds that may be given, and how many are free, by area."""
    # The held beds are read once, not looked up for each bed.
    held = select(Stay.bed_id).distinct().where(Stay.status.in_(LIVE), _holds(today, today))
    taken = held.subquery()
    rows = session.execute(
        select(
            Property.area_id,
            func.count(Bed.id),
            func.count(Bed.id).filter(taken.c.bed_id.is_(None)),
        )
        .join(Room, Room.property_id == Property.id)
        .join(Bed, Bed.room_id == Room.id)
        .outerjoin(taken, taken.c.bed_id == Bed.id)
        .where(Property.status == "VERIFIED", Room.checked, ~Bed.closed, *visible(actor))
        .group_by(Property.area_id)
    )
    return {area_id: (beds, free) for area_id, beds, free in rows}


def residents(session: Session, actor: Actor, until: date) -> tuple[int, int, Decimal]:
    """People staying now, how many of them leave by a day, and their agreed monthly rent."""
    row = session.execute(
        select(
            func.count(),
            func.count().filter(Stay.end_date <= until),
            func.coalesce(func.sum(Stay.rent), 0),
        ).where(Stay.status == "STAYING", *visible_stays(actor))
    ).one()
    return row[0], row[1], row[2]


def room(session: Session, room_id: int, lock: bool = False) -> Room | None:
    """The caller has checked the property, or checks it next."""
    query = select(Room).where(Room.id == room_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def rooms_of(session: Session, property_id: int) -> Sequence[Room]:
    return session.scalars(select(Room).where(Room.property_id == property_id)).all()


def beds(session: Session, room_id: int) -> Sequence[Bed]:
    return session.scalars(select(Bed).where(Bed.room_id == room_id).order_by(Bed.number)).all()


def free_beds(session: Session, room_id: int, day: date, today: date) -> Sequence[Bed]:
    return session.scalars(
        select(Bed)
        .where(Bed.room_id == room_id, ~Bed.closed, ~busy(day, today))
        .order_by(Bed.number)
    ).all()


def photos(session: Session, property_id: int) -> Sequence[PropertyPhoto]:
    return session.scalars(
        select(PropertyPhoto)
        .where(PropertyPhoto.property_id == property_id)
        .order_by(PropertyPhoto.id)
    ).all()


def by_owner_names(
    session: Session, owner_ids: Collection[int], lower_names: Collection[str]
) -> dict[tuple[int, str], Property]:
    rows = session.scalars(
        select(Property).where(
            Property.owner_id.in_(owner_ids), func.lower(Property.name).in_(lower_names)
        )
    )
    return {(row.owner_id, row.name.lower()): row for row in rows}


def room_names(session: Session, property_ids: Collection[int]) -> set[tuple[int, str]]:
    rows = session.execute(
        select(Room.property_id, func.lower(Room.name)).where(Room.property_id.in_(property_ids))
    ).tuples()
    return set(rows)


# --- stays


def get_stay(session: Session, actor: Actor, stay_id: int, lock: bool = False) -> Stay | None:
    query = select(Stay).where(Stay.id == stay_id, *visible_stays(actor))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def search_stays(
    session: Session, actor: Actor, statuses: Collection[str], offset: int, limit: int
) -> Sequence[Stay]:
    return session.scalars(
        select(Stay)
        .where(Stay.status.in_(statuses), *visible_stays(actor))
        .order_by(Stay.start_date.desc(), Stay.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()


def count_requests(session: Session, actor: Actor) -> int:
    query = select(func.count(Stay.id)).where(Stay.status == "REQUESTED", *visible_stays(actor))
    return session.scalar(query) or 0


def open_request(session: Session, worker_id: int) -> Stay | None:
    return session.scalar(
        select(Stay).where(Stay.worker_id == worker_id, Stay.status == "REQUESTED")
    )


def holds_bed(session: Session, worker_id: int, day: date) -> bool:
    query = select(
        exists().where(
            Stay.worker_id == worker_id,
            Stay.status.in_(LIVE),
            or_(Stay.end_date.is_(None), Stay.end_date > day),
        )
    )
    return bool(session.scalar(query))


def current(session: Session, worker_id: int) -> Stay | None:
    return session.scalar(select(Stay).where(Stay.worker_id == worker_id, Stay.status == "STAYING"))


def places(
    session: Session, stay_ids: Collection[int]
) -> dict[int, tuple[Property, Room, Bed | None]]:
    rows = session.execute(
        select(Stay.id, Property, Room, Bed)
        .join(Property, Property.id == Stay.property_id)
        .join(Room, Room.id == Stay.room_id)
        .outerjoin(Bed, Bed.id == Stay.bed_id)
        .where(Stay.id.in_(stay_ids))
    )
    return {stay_id: (place, room, bed) for stay_id, place, room, bed in rows}
