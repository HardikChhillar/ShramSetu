"""Invented rooms of the demo owner: two checked properties, one waiting, a request, and the demo
worker in a bed."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.modules.auth.models import User, UserArea
from app.modules.housing.models import Bed, Property, Room, Stay
from app.modules.workers import service as workers

# Name, who can stay, notes, checked, and rooms with beds, rent and deposit.
PLACES = [
    ("Shanti PG (sample)", "ANY", "Water all day. Shared toilets. Kitchen.", True,
     [("Room 1", 4, 2200, 1000), ("Room 2", 4, 2200, 1000), ("Room 3", 2, 3200, 2000)]),
    ("Sakhi House (sample)", "WOMEN", "Food included. Gate closes at 22:00.", True,
     [("Room A", 3, 3500, 1500), ("Room B", 3, 3500, 1500)]),
    ("New Block (sample)", "MEN", "", False, [("Hall", 8, 1500, 0)]),
]  # fmt: skip


def seed_housing(session: Session, now: datetime) -> None:
    if session.scalar(select(Property.id).limit(1)) is not None:
        return
    users = {u.role: u for u in session.scalars(select(User).where(User.is_sample))}
    owner, manager, me = users["owner"], users["area_manager"], users["worker"].worker_id or 0
    area_id, today = workers.get_many(session, [me])[me].area_id, ist_date(now)
    if session.get(UserArea, (owner.id, area_id)) is None:
        session.add(UserArea(user_id=owner.id, area_id=area_id))
    rooms = []
    for n, (name, guests, notes, checked, here) in enumerate(PLACES, start=1):
        place = Property(
            area_id=area_id,
            owner_id=owner.id,
            name=name,
            address=f"House {n}, Sample Colony",
            guests=guests,
            notes=notes,
            status="VERIFIED" if checked else "WAITING",
            checked_by=manager.id if checked else None,
            checked_at=now if checked else None,
        )
        session.add(place)
        session.flush()
        for room_name, beds, rent, deposit in here:
            room = Room(
                property_id=place.id, name=room_name, rent=rent, deposit=deposit, checked=checked
            )
            session.add(room)
            session.flush()
            session.add_all(Bed(room_id=room.id, number=b) for b in range(1, beds + 1))
            rooms.append(room)
    session.flush()
    beds_of = {
        room.id: list(
            session.scalars(select(Bed.id).where(Bed.room_id == room.id).order_by(Bed.id))
        )
        for room in rooms
    }
    # Neighbours of the demo worker: room, bed, days ago (or ahead), state.
    for offset, room, bed, days, state in [
        (0, rooms[0], 0, 60, "STAYING"),
        (1, rooms[0], 1, 45, "STAYING"),
        (2, rooms[0], 2, 20, "STAYING"),
        (3, rooms[2], 0, -3, "CONFIRMED"),
        (4, rooms[1], None, -1, "REQUESTED"),
    ]:
        session.add(
            Stay(
                area_id=area_id,
                property_id=room.property_id,
                room_id=room.id,
                bed_id=None if bed is None else beds_of[room.id][bed],
                worker_id=me + offset,
                status=state,
                rent=room.rent,
                deposit=room.deposit,
                start_date=today - timedelta(days=days),
                created_by=manager.id,
                created_at=now,
                confirmed_by=None if state == "REQUESTED" else owner.id,
            )
        )
    session.commit()
