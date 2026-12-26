"""Stays: REQUESTED -> CONFIRMED -> STAYING -> ENDED, or REFUSED or CANCELLED before arrival.

Rent is shown and recorded. The worker pays the owner: we never collect it, and nothing here reaches
payroll.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.i18n import translate
from app.core.permissions import Actor
from app.integrations.sms import SmsSender
from app.modules.auth import accounts
from app.modules.housing import repository
from app.modules.housing.listing import words
from app.modules.housing.models import GUESTS, LIVE, Bed, Property, Room, Stay
from app.modules.workers import service as workers
from app.modules.workers.models import Worker

PAGE = 20
AHEAD = timedelta(days=30)
NOTICE = timedelta(days=60)
GROUPS = {
    "requests": ("REQUESTED",),
    "coming": ("CONFIRMED",),
    "staying": ("STAYING",),
    "past": ("ENDED", "REFUSED", "CANCELLED"),
}


# --- finding a room


def _me(session: Session, actor: Actor) -> Worker:
    actor.require("worker")
    worker = workers.own_record(session, actor)
    if worker is None:
        raise Forbidden("enrol_first")
    return worker


def offers(
    session: Session, actor: Actor, max_rent: Decimal | None, guests: str, page: int, now: datetime
) -> tuple[list[tuple[Property, Decimal, int]], bool]:
    """Checked properties in the worker's area with a free bed. Cheapest first."""
    worker, today = _me(session, actor), ist_date(now)
    found = repository.offers(
        session,
        worker.area_id,
        today,
        today,
        max_rent,
        guests if guests in GUESTS else "",
        (page - 1) * PAGE,
        PAGE + 1,
    )
    return found[:PAGE], len(found) > PAGE


def offer(
    session: Session, actor: Actor, property_id: int, now: datetime
) -> tuple[Property, list[tuple[Room, int, int]]]:
    """One property as workers see it: only checked rooms, no owner's name or number."""
    worker, today = _me(session, actor), ist_date(now)
    place = repository.get_offered(session, worker.area_id, property_id)
    if place is None:
        raise NotFound("place_not_found")
    return place, repository.rooms(session, place.id, today, today, checked_only=True)


# --- giving a bed


def _start(day: date | None, today: date) -> date:
    if day is None or not today <= day <= today + AHEAD:
        raise AppError("start_invalid")
    return day


def _problem(exc: IntegrityError) -> Conflict:
    name = getattr(getattr(exc.orig, "diag", None), "constraint_name", "") or ""
    if name.endswith(("one_bed", "stay_worker_now")):
        return Conflict("has_room")
    if name.endswith("stay_request"):
        return Conflict("request_open")
    if name.endswith("stay_bed_now"):
        return Conflict("bed_not_empty")
    return Conflict("bed_taken")


def _commit(session: Session) -> None:
    """The database has the last word on who holds a bed."""
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise _problem(exc) from exc


def _new(
    actor: Actor, place: Property, room: Room, worker: Worker, start: date, now: datetime
) -> Stay:
    return Stay(
        area_id=place.area_id,
        property_id=place.id,
        room_id=room.id,
        worker_id=worker.id,
        status="REQUESTED",
        rent=room.rent,
        deposit=room.deposit,
        start_date=start,
        created_by=actor.user_id,
        created_at=now,
    )


def request(
    session: Session, actor: Actor, room_id: int, day: date | None, now: datetime
) -> tuple[Stay, bool]:
    """A worker asks for a bed in a room. Returns the stay and whether it is new."""
    worker, today = _me(session, actor), ist_date(now)
    if worker.status != "VERIFIED":
        raise Conflict("not_verified_yet")
    room = repository.room(session, room_id)
    place = repository.get_offered(session, worker.area_id, room.property_id) if room else None
    if room is None or place is None or not room.checked:
        raise NotFound("place_not_found")
    earlier = repository.open_request(session, worker.id)
    if earlier is not None:
        if earlier.room_id == room.id:
            return earlier, False  # a repeated tap
        raise Conflict("request_open")
    start = _start(day, today)
    if repository.holds_bed(session, worker.id, start):
        raise Conflict("has_room")
    if not repository.free_beds(session, room.id, start, today):
        raise Conflict("room_full")
    stay = _new(actor, place, room, worker, start, now)
    session.add(stay)
    _commit(session)
    return stay, True


def _give_bed(
    session: Session, actor: Actor, stay: Stay, place: Property, bed_id: int | None, today: date
) -> None:
    """Without a choice, the first free bed. Locks the room, so its beds stay open meanwhile."""
    room = repository.room(session, stay.room_id, lock=True)
    if place.status != "VERIFIED" or room is None or not room.checked:
        raise Conflict("place_not_checked")
    stay.start_date = max(stay.start_date, today)
    free = repository.free_beds(session, room.id, stay.start_date, today)
    bed = next((b for b in free if bed_id in (None, b.id)), None)
    if bed is None:
        raise Conflict("bed_taken" if free else "room_full")
    stay.bed_id, stay.status, stay.confirmed_by = bed.id, "CONFIRMED", actor.user_id


def allot(
    session: Session,
    actor: Actor,
    property_id: int,
    room_id: int,
    worker_code: str,
    day: date | None,
    now: datetime,
) -> Stay:
    """Our staff give a bed to a worker who asked them in person."""
    actor.require("area_manager", "admin")
    place = repository.get(session, actor, property_id)
    room = repository.room(session, room_id)
    if place is None or room is None or room.property_id != place.id:
        raise NotFound("place_not_found")
    known = workers.by_codes(session, [worker_code.strip()]).get(worker_code.strip())
    if known is None:
        raise AppError("worker_not_found")
    try:
        worker = workers.get(session, actor, known.id)
    except NotFound as exc:
        raise AppError("worker_not_found") from exc
    if worker.status != "VERIFIED":
        raise Conflict("worker_not_verified")
    if repository.open_request(session, worker.id) is not None:
        raise Conflict("request_open_staff")
    today = ist_date(now)
    stay = _new(actor, place, room, worker, _start(day, today), now)
    _give_bed(session, actor, stay, place, None, today)
    session.add(stay)
    _commit(session)
    return stay


def _stay(session: Session, actor: Actor, stay_id: int, *statuses: str) -> Stay:
    stay = repository.get_stay(session, actor, stay_id, lock=True)
    if stay is None:
        raise NotFound("stay_not_found")
    if statuses and stay.status not in statuses:
        raise Conflict("stay_moved_on")
    return stay


def confirm(
    session: Session, actor: Actor, stay_id: int, bed_id: int | None, now: datetime
) -> None:
    actor.require("owner", "area_manager", "admin")
    stay = _stay(session, actor, stay_id, "REQUESTED")
    place = repository.get(session, actor, stay.property_id)
    if place is None:
        raise NotFound("stay_not_found")
    _give_bed(session, actor, stay, place, bed_id, ist_date(now))
    _commit(session)


def refuse(session: Session, actor: Actor, stay_id: int, reason: str) -> None:
    actor.require("owner", "area_manager", "admin")
    stay = _stay(session, actor, stay_id, "REQUESTED")
    stay.status, stay.reason = "REFUSED", words(reason, 300, "reason_missing")
    session.commit()


def cancel(session: Session, actor: Actor, stay_id: int, reason: str) -> None:
    """Before arrival. The worker need not give a reason; the others must."""
    if actor.role == "worker":
        stay = _stay(session, actor, stay_id, "REQUESTED", "CONFIRMED")
        stay.reason = words(reason, 300) or None
    else:
        actor.require("owner", "area_manager", "admin")
        stay = _stay(session, actor, stay_id, "CONFIRMED")
        stay.reason = words(reason, 300, "reason_missing")
    stay.status = "CANCELLED"
    session.commit()


def arrive(session: Session, actor: Actor, stay_id: int, now: datetime) -> None:
    """The worker moved in. The stay counts from this day."""
    actor.require("owner", "area_manager", "admin")
    stay, today = _stay(session, actor, stay_id, "CONFIRMED"), ist_date(now)
    if today < stay.start_date:
        raise Conflict("too_early")
    stay.status, stay.start_date = "STAYING", today
    _commit(session)


def plan_leaving(
    session: Session, actor: Actor, stay_id: int, day: date | None, now: datetime
) -> None:
    """The worker says when they will leave, so that the bed can be given on from that day. No date
    takes it back, unless the bed is already promised to someone."""
    actor.require("worker", "area_manager", "admin")
    stay, today = _stay(session, actor, stay_id, "STAYING"), ist_date(now)
    if day is not None and not today <= day <= today + NOTICE:
        raise AppError("leaving_invalid")
    stay.end_date = day
    _commit(session)


def end(session: Session, actor: Actor, stay_id: int, day: date | None, now: datetime) -> None:
    """The worker has left. Either side can record it."""
    stay = _stay(session, actor, stay_id, "STAYING")
    if day is None or not stay.start_date <= day <= ist_date(now):
        raise AppError("left_invalid")
    stay.status, stay.end_date = "ENDED", day
    _commit(session)


# --- reading


@dataclass(frozen=True)
class StayView:
    """A stay as this person may see it."""

    stay: Stay
    place: Property
    room: Room
    bed: Bed | None
    worker: Worker | None
    worker_phone: str | None
    owner: str | None
    owner_phone: str | None


def _views(session: Session, actor: Actor, stays: Sequence[Stay]) -> list[StayView]:
    """Owner and worker learn who the other is when the booking is confirmed. Phone numbers go again
    when the stay is over."""
    places = repository.places(session, [s.id for s in stays])
    staff = actor.role in ("area_manager", "admin")
    known = {s.id for s in stays if staff or s.status in (*LIVE, "ENDED")}
    reachable = {s.id for s in stays if staff or s.status in LIVE}
    show_worker, show_owner = actor.role != "worker", actor.role != "owner"
    people = workers.get_many(session, {s.worker_id for s in stays if s.id in known})
    phones = accounts.worker_phones(session, {s.worker_id for s in stays if s.id in reachable})
    owners = {places[s.id][0].owner_id for s in stays}
    names, owner_phones = accounts.names(session, owners), accounts.phones(session, owners)
    found = []
    for stay in stays:
        place, room, bed = places[stay.id]
        seen, call = stay.id in known, stay.id in reachable
        found.append(
            StayView(
                stay=stay,
                place=place,
                room=room,
                bed=bed,
                worker=people.get(stay.worker_id) if show_worker and seen else None,
                worker_phone=phones.get(stay.worker_id) if show_worker and call else None,
                owner=names.get(place.owner_id) if show_owner and seen else None,
                owner_phone=owner_phones.get(place.owner_id) if show_owner and call else None,
            )
        )
    return found


def get(session: Session, actor: Actor, stay_id: int) -> StayView:
    actor.require("worker", "owner", "area_manager", "admin")
    stay = repository.get_stay(session, actor, stay_id)
    if stay is None:
        raise NotFound("stay_not_found")
    return _views(session, actor, [stay])[0]


def search(session: Session, actor: Actor, group: str, page: int) -> tuple[list[StayView], bool]:
    """A worker's own stays, or one group of those someone manages."""
    actor.require("worker", "owner", "area_manager", "admin")
    statuses = GROUPS.get(group, GROUPS["requests"])
    if actor.role == "worker":
        statuses = tuple(s for each in GROUPS.values() for s in each)
    found = repository.search_stays(session, actor, statuses, (page - 1) * PAGE, PAGE + 1)
    return _views(session, actor, found[:PAGE]), len(found) > PAGE


def free_beds(session: Session, view: StayView, now: datetime) -> Sequence[Bed]:
    """Beds to choose from when confirming a stay from `get`."""
    today = ist_date(now)
    return repository.free_beds(session, view.room.id, max(view.stay.start_date, today), today)


def count_requests(session: Session, actor: Actor) -> int:
    return repository.count_requests(session, actor) if actor.role != "worker" else 0


# --- for the dashboards


def beds_by_area(session: Session, actor: Actor, now: datetime) -> dict[int, tuple[int, int]]:
    """Open beds that may be given, and how many are free, by area."""
    return repository.beds_by_area(session, actor, ist_date(now))


def residents(session: Session, actor: Actor, now: datetime) -> tuple[int, int, Decimal]:
    """People staying now, how many leave within 30 days, and their agreed monthly rent."""
    return repository.residents(session, actor, ist_date(now) + AHEAD)


# --- for tickets


def current_stay(session: Session, worker_id: int) -> int | None:
    stay = repository.current(session, worker_id)
    return stay.id if stay else None


def place_names(session: Session, stay_ids: Collection[int]) -> dict[int, str]:
    """Property and room of stays, for tickets the caller has already scoped."""
    found = repository.places(session, stay_ids)
    return {stay_id: f"{place.name}, {room.name}" for stay_id, (place, room, _) in found.items()}


# --- messages


def _send(sms: SmsSender, phones: Collection[str], key: str) -> None:
    text = " ".join(translate(lang, key) for lang in ("hi", "en"))
    for phone in phones:
        sms.send(phone, text)


def notify_worker(session: Session, stay_id: int, sms: SmsSender) -> None:
    """Says only that there is news. The message holds no names or places."""
    stay = session.get(Stay, stay_id)
    if stay is not None:
        phones = accounts.worker_phones(session, [stay.worker_id])
        _send(sms, phones.values(), "sms.ROOM_WORKER")


def notify_owner(session: Session, property_id: int, sms: SmsSender) -> None:
    place = session.get(Property, property_id)
    if place is not None:
        _send(sms, accounts.phones(session, [place.owner_id]).values(), "sms.ROOM_OWNER")
