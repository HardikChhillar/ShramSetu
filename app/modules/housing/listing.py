"""Properties, rooms and beds: entered by owners or our staff, checked by our staff."""

import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, NotFound
from app.core.files import clean_jpeg, signed_url
from app.core.permissions import Actor
from app.core.redact import remove_long_numbers
from app.integrations.storage import Storage
from app.modules.allocation.compliance import money
from app.modules.auth import accounts
from app.modules.billing.gst import amount
from app.modules.housing import repository
from app.modules.housing.models import GUESTS, Bed, Property, PropertyPhoto, Room

PAGE = 50
MAX_BEDS = 50
MAX_PHOTOS = 3
MAX_RENT = Decimal(100_000)


def words(value: str, longest: int, needed: str = "") -> str:
    """Tidy text; `needed` is the error code when it is too short."""
    value = remove_long_numbers(" ".join(value.split()))[:longest]
    if needed and len(value) < 2:
        raise AppError(needed)
    return value


def parse_property(values: Mapping[str, str]) -> dict[str, str]:
    if values.get("guests") not in GUESTS:
        raise AppError("guests_needed")
    return {
        "name": words(values.get("name", ""), 120, "place_name_needed"),
        "address": words(values.get("address", ""), 300, "address_invalid"),
        "guests": values["guests"],
        "notes": words(values.get("notes", ""), 500),
    }


@dataclass(frozen=True)
class RoomInput:
    name: str
    beds: int
    rent: Decimal
    deposit: Decimal


def parse_room(name: str, beds: str, rent: Decimal | None, deposit: Decimal | None) -> RoomInput:
    if len(name.split()) == 0:
        raise AppError("room_name_needed")
    if not beds.strip().isdecimal() or not 0 <= int(beds) <= MAX_BEDS:
        raise AppError("beds_invalid")
    if rent is None or not 0 < rent <= MAX_RENT:
        raise AppError("amount_invalid")
    if deposit is None or deposit > MAX_RENT:
        raise AppError("amount_invalid")
    return RoomInput(words(name, 40), int(beds), rent, deposit)


# --- reading


def get(session: Session, actor: Actor, property_id: int, lock: bool = False) -> Property:
    actor.require("owner", "area_manager", "admin")
    found = repository.get(session, actor, property_id, lock)
    if found is None:
        raise NotFound("place_not_found")
    return found


def search(
    session: Session, actor: Actor, to_check: bool, text: str, page: int
) -> tuple[Sequence[Property], bool]:
    actor.require("owner", "area_manager", "admin")
    found = repository.search(session, actor, to_check, text.strip(), (page - 1) * PAGE, PAGE + 1)
    return found[:PAGE], len(found) > PAGE


def count_to_check(session: Session, actor: Actor) -> int:
    return repository.count_to_check(session, actor)


def bed_totals(
    session: Session, places: Sequence[Property], now: datetime
) -> dict[int, tuple[int, int]]:
    """Open and free beds of properties from `search`."""
    return repository.bed_totals(session, [p.id for p in places], ist_date(now))


def rooms(session: Session, place: Property, now: datetime) -> list[tuple[Room, int, int]]:
    """For a property from `get`: rooms, open beds, free beds."""
    return repository.rooms(session, place.id, ist_date(now), ist_date(now))


def photo_urls(session: Session, actor: Actor, place: Property, now: datetime) -> dict[int, str]:
    """For a property from `get` or `stays.offer`, which check access."""
    return {
        photo.id: signed_url(actor, photo.storage_key, now)
        for photo in repository.photos(session, place.id)
    }


# --- changing


def owner_choices(session: Session, actor: Actor) -> dict[int, str]:
    """Owners for whom our staff may enter a property."""
    if actor.role == "owner":
        return {}
    return accounts.owners(session, None if actor.role == "admin" else actor.area_ids)


def area_choices(session: Session, actor: Actor) -> dict[int, str]:
    names = accounts.area_names(session)
    if actor.role == "area_manager":
        return {key: name for key, name in names.items() if key in actor.area_ids}
    return names


def _changed(actor: Actor, place: Property) -> None:
    """What the owner changes is hidden from workers until our staff have looked at it."""
    place.version += 1
    if actor.role == "owner" and place.status == "VERIFIED":
        place.status = "WAITING"


def _save(session: Session, code: str) -> None:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict(code) from exc


def add(
    session: Session, actor: Actor, values: Mapping[str, str], area_id: int, owner_id: int
) -> Property:
    actor.require("owner", "area_manager", "admin")
    owner = actor.user_id
    if actor.role != "owner":
        if owner_id not in owner_choices(session, actor):
            raise AppError("owner_needed")
        owner = owner_id
    if area_id not in area_choices(session, actor):
        raise AppError("area_choose")
    place = Property(owner_id=owner, area_id=area_id, **parse_property(values))
    session.add(place)
    _save(session, "place_exists")
    return place


def change(session: Session, actor: Actor, property_id: int, values: Mapping[str, str]) -> None:
    place = get(session, actor, property_id, lock=True)
    new = parse_property(values)
    if any(getattr(place, name) != value for name, value in new.items()):
        for name, value in new.items():
            setattr(place, name, value)
        _changed(actor, place)
    _save(session, "place_exists")


def save_room(
    session: Session,
    actor: Actor,
    property_id: int,
    room_id: int | None,
    data: RoomInput,
    now: datetime,
) -> None:
    """Add or change a room. A new room and more beds wait for a check; the rent does not, and
    counts for new requests only."""
    place = get(session, actor, property_id, lock=True)
    staff = actor.role != "owner"
    if room_id is None:
        room = Room(property_id=place.id, name=data.name, rent=data.rent, deposit=data.deposit)
        room.checked = staff and place.status == "VERIFIED"
        session.add(room)
        place.version += 1
    else:
        found = repository.room(session, room_id, lock=True)
        if found is None or found.property_id != place.id:
            raise NotFound("place_not_found")
        room = found
        room.name, room.rent, room.deposit = data.name, data.rent, data.deposit
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("room_exists") from exc
    if _set_beds(session, room, data.beds, now) and room_id is not None:
        place.version += 1
        room.checked = room.checked and staff
    _save(session, "room_exists")


def _set_beds(session: Session, room: Room, wanted: int, now: datetime) -> bool:
    """Open or close beds. Returns whether there are more than before."""
    beds, today = repository.beds(session, room.id), ist_date(now)
    is_open = [bed for bed in beds if not bed.closed]
    if wanted < len(is_open):
        free = {bed.id for bed in repository.free_beds(session, room.id, today, today)}
        spare = [bed for bed in reversed(is_open) if bed.id in free]
        if len(spare) < len(is_open) - wanted:
            raise Conflict("beds_in_use")
        for bed in spare[: len(is_open) - wanted]:
            bed.closed = True
        return False
    missing = wanted - len(is_open)
    for bed in [bed for bed in beds if bed.closed][:missing]:
        bed.closed = False
        missing -= 1
    last = max((bed.number for bed in beds), default=0)
    session.add_all(Bed(room_id=room.id, number=last + n) for n in range(1, missing + 1))
    return wanted > len(is_open)


def add_photo(
    session: Session, actor: Actor, property_id: int, content: bytes | None, storage: Storage
) -> None:
    place = get(session, actor, property_id, lock=True)
    if not content:
        raise AppError("photo_invalid")
    if len(repository.photos(session, place.id)) >= MAX_PHOTOS:
        raise Conflict("photos_full")
    clean = clean_jpeg(content)
    key = f"properties/{place.id}/{secrets.token_hex(16)}.jpg"
    storage.save(key, clean)
    session.add(PropertyPhoto(property_id=place.id, storage_key=key))
    _changed(actor, place)
    session.commit()


def remove_photo(
    session: Session, actor: Actor, property_id: int, photo_id: int, storage: Storage
) -> None:
    place = get(session, actor, property_id, lock=True)
    photo = next((p for p in repository.photos(session, place.id) if p.id == photo_id), None)
    if photo is None:
        return  # a repeated tap
    session.delete(photo)
    session.commit()
    storage.delete(photo.storage_key)


# --- the check


def send_for_check(session: Session, actor: Actor, property_id: int) -> None:
    place = get(session, actor, property_id, lock=True)
    if place.status not in ("DRAFT", "REFUSED"):
        raise Conflict("place_moved_on")
    if not repository.rooms_of(session, place.id):
        raise Conflict("room_needed")
    place.status, place.status_reason = "WAITING", None
    session.commit()


def verify(session: Session, actor: Actor, property_id: int, version: int, now: datetime) -> None:
    """Our staff looked at the property, its rooms and its beds, as shown in this version."""
    actor.require("area_manager", "admin")
    place = get(session, actor, property_id, lock=True)
    rooms_here = repository.rooms_of(session, place.id)
    if place.version != version:
        raise Conflict("place_changed")
    if place.status not in ("WAITING", "VERIFIED"):
        raise Conflict("place_moved_on")
    if not rooms_here:
        raise Conflict("room_needed")
    place.status, place.status_reason = "VERIFIED", None
    place.checked_by, place.checked_at = actor.user_id, now
    for room in rooms_here:
        room.checked = True
    session.commit()


def refuse(session: Session, actor: Actor, property_id: int, reason: str) -> None:
    """Hide a property, now or later. People who already stay there are not affected."""
    actor.require("area_manager", "admin")
    place = get(session, actor, property_id, lock=True)
    if place.status not in ("WAITING", "VERIFIED"):
        raise Conflict("place_moved_on")
    place.status_reason = words(reason, 300, "reason_missing")
    place.status = "REFUSED"
    session.commit()


# --- import


@dataclass(frozen=True)
class ImportedRoom:
    owner_id: int
    area_id: int
    place: Mapping[str, str]  # from parse_property
    room: RoomInput


def imported_room(data: Mapping[str, str]) -> tuple[dict[str, str], RoomInput]:
    """A row of the file as a property and a room."""
    guests = {"men": "MEN", "male": "MEN", "women": "WOMEN", "female": "WOMEN"}
    place = parse_property(
        {
            "name": data["property"],
            "address": data["address"],
            "guests": guests.get(data["guests"].strip().lower(), "ANY"),
        }
    )
    return place, parse_room(
        data["room"], data["beds"], money(data["rent"]), amount(data.get("deposit") or "0")
    )


def known_rooms(
    session: Session, wanted: Sequence[tuple[int, str, str]]
) -> set[tuple[int, str, str]]:
    """Which (owner, lower-case property, lower-case room) are there already."""
    places = repository.by_owner_names(
        session, {owner for owner, _, _ in wanted}, {name for _, name, _ in wanted}
    )
    names = repository.room_names(session, [p.id for p in places.values()])
    return {
        (owner, place, room)
        for owner, place, room in wanted
        if (found := places.get((owner, place))) is not None and (found.id, room) in names
    }


def add_imported(session: Session, items: Sequence[ImportedRoom]) -> list[int]:
    """One item per room. Everything waits for a check. The caller commits."""
    places = repository.by_owner_names(
        session, {i.owner_id for i in items}, {i.place["name"].lower() for i in items}
    )
    made = []
    for item in items:
        key = (item.owner_id, item.place["name"].lower())
        if key not in places:
            places[key] = Property(
                owner_id=item.owner_id, area_id=item.area_id, status="WAITING", **item.place
            )
            session.add(places[key])
            session.flush()
        data = item.room
        room = Room(
            property_id=places[key].id, name=data.name, rent=data.rent, deposit=data.deposit
        )
        places[key].version += 1
        session.add(room)
        session.flush()
        session.add_all(Bed(room_id=room.id, number=n) for n in range(1, data.beds + 1))
        made.append(room.id)
    session.flush()
    return made
