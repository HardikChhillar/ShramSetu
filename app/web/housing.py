"""Rooms for workers, properties for owners and our staff, and the stays that connect them."""

from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.integrations.storage import get_storage
from app.jobs import notify_room_owner, notify_room_worker
from app.modules.allocation.compliance import money
from app.modules.auth import accounts
from app.modules.auth.deps import CurrentActor, Db
from app.modules.billing.gst import amount
from app.modules.housing import listing, service
from app.modules.housing.models import GUESTS
from app.modules.workers.rules import parse_date
from app.web.account import go
from app.web.demands import number
from app.web.render import render
from app.web.workers import Photo, photo_bytes

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]
Page = Annotated[int, Query(ge=1, le=100_000)]


# --- the worker looks for a room


@router.get("/rooms")
def find(
    request: Request,
    session: Db,
    actor: CurrentActor,
    rent: str = "",
    guests: str = "",
    page: Page = 1,
) -> HTMLResponse:
    found, more = service.offers(session, actor, money(rent), guests, page, utcnow())
    return render(
        request,
        "rooms.html",
        offers=found,
        more=more,
        page=page,
        rent=rent,
        guests=guests,
        all_guests=GUESTS,
    )


def place_page(
    request: Request, session: Db, actor: Actor, property_id: int, error: AppError | None = None
) -> HTMLResponse:
    now = utcnow()
    place, rooms = service.offer(session, actor, property_id, now)
    today = ist_date(now)
    return render(
        request,
        "place.html",
        error.status if error else 200,
        error=error.code if error else "",
        p=place,
        rooms=rooms,
        photos=listing.photo_urls(session, actor, place, now),
        today=today,
        latest=today + service.AHEAD,
    )


@router.get("/rooms/{property_id}")
def one_place(request: Request, session: Db, actor: CurrentActor, property_id: int) -> HTMLResponse:
    return place_page(request, session, actor, property_id)


@router.post("/rooms/{property_id}")
def ask(
    request: Request,
    session: Db,
    actor: CurrentActor,
    property_id: int,
    room_id: Text = "",
    start_date: Text = "",
) -> Response:
    try:
        stay, new = service.request(
            session, actor, number(room_id), parse_date(start_date), utcnow()
        )
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return place_page(request, session, actor, property_id, exc)
    if new:
        notify_room_owner.send(stay.property_id)
    return go(f"/stays/{stay.id}")


# --- stays


@router.get("/stays")
def stays(
    request: Request, session: Db, actor: CurrentActor, group: str = "", page: Page = 1
) -> HTMLResponse:
    group = group if group in service.GROUPS else "requests"
    found, more = service.search(session, actor, group, page)
    return render(
        request,
        "stays.html",
        stays=found,
        more=more,
        page=page,
        group=group,
        groups=service.GROUPS,
        looking=not any(v.stay.status in ("REQUESTED", "CONFIRMED", "STAYING") for v in found),
    )


def stay_page(
    request: Request, session: Db, actor: Actor, stay_id: int, error: AppError | None = None
) -> HTMLResponse:
    now = utcnow()
    today, view = ist_date(now), service.get(session, actor, stay_id)
    choosing = view.stay.status == "REQUESTED" and actor.role != "worker"
    return render(
        request,
        "stay.html",
        error.status if error else 200,
        error=error.code if error else "",
        v=view,
        s=view.stay,
        beds=service.free_beds(session, view, now) if choosing else [],
        today=today,
        latest=today + service.NOTICE,
    )


@router.get("/stays/{stay_id}")
def one_stay(request: Request, session: Db, actor: CurrentActor, stay_id: int) -> HTMLResponse:
    return stay_page(request, session, actor, stay_id)


@router.post("/stays/{stay_id}")
def change_stay(
    request: Request,
    session: Db,
    actor: CurrentActor,
    stay_id: int,
    action: Text = "",
    bed_id: Text = "",
    day: Text = "",
    reason: Text = "",
) -> Response:
    now = utcnow()
    try:
        match action:
            case "confirm":
                service.confirm(session, actor, stay_id, number(bed_id) or None, now)
            case "refuse":
                service.refuse(session, actor, stay_id, reason)
            case "cancel":
                service.cancel(session, actor, stay_id, reason)
            case "arrive":
                service.arrive(session, actor, stay_id, now)
            case "leaving":
                if day and parse_date(day) is None:
                    raise AppError("leaving_invalid")
                service.plan_leaving(session, actor, stay_id, parse_date(day), now)
            case "end":
                service.end(session, actor, stay_id, parse_date(day), now)
            case _:
                raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return stay_page(request, session, actor, stay_id, exc)
    # Tell the other side. Our staff act for either, so then both hear of it.
    if actor.role != "worker":
        notify_room_worker.send(stay_id)
    if actor.role != "owner":
        notify_room_owner.send(service.get(session, actor, stay_id).place.id)
    return go(f"/stays/{stay_id}")


# --- properties, for owners and our staff


@router.get("/properties")
def properties(
    request: Request,
    session: Db,
    actor: CurrentActor,
    q: str = "",
    check: bool = False,
    page: Page = 1,
) -> HTMLResponse:
    found, more = listing.search(session, actor, check, q[:80], page)
    return render(
        request,
        "properties.html",
        places=found,
        beds=listing.bed_totals(session, found, utcnow()),
        owners=accounts.names(session, {p.owner_id for p in found}),
        more=more,
        page=page,
        q=q,
        check=check,
    )


def form_page(
    request: Request,
    session: Db,
    actor: Actor,
    values: Mapping[str, str],
    editing: int | None = None,
    error: AppError | None = None,
) -> HTMLResponse:
    actor.require("owner", "area_manager", "admin")
    return render(
        request,
        "property_form.html",
        error.status if error else 200,
        error=error.code if error else "",
        v=values,
        editing=editing,
        areas=listing.area_choices(session, actor),
        owners=listing.owner_choices(session, actor),
        all_guests=GUESTS,
    )


@router.get("/properties/new")
def new_property(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return form_page(request, session, actor, {})


@router.post("/properties/new")
def add_property(
    request: Request,
    session: Db,
    actor: CurrentActor,
    name: Text = "",
    address: Text = "",
    guests: Text = "",
    notes: Text = "",
    area_id: Text = "",
    owner_id: Text = "",
) -> Response:
    values = {"name": name, "address": address, "guests": guests, "notes": notes}
    try:
        place = listing.add(session, actor, values, number(area_id), number(owner_id))
    except AppError as exc:
        if exc.status == 403:
            raise
        session.rollback()
        values |= {"area_id": area_id, "owner_id": owner_id}
        return form_page(request, session, actor, values, error=exc)
    return go(f"/properties/{place.id}")


@router.get("/properties/{property_id}/edit")
def edit_property(
    request: Request, session: Db, actor: CurrentActor, property_id: int
) -> HTMLResponse:
    place = listing.get(session, actor, property_id)
    values = {
        "name": place.name,
        "address": place.address,
        "guests": place.guests,
        "notes": place.notes,
    }
    return form_page(request, session, actor, values, place.id)


@router.post("/properties/{property_id}/edit")
def save_property(
    request: Request,
    session: Db,
    actor: CurrentActor,
    property_id: int,
    name: Text = "",
    address: Text = "",
    guests: Text = "",
    notes: Text = "",
) -> Response:
    values = {"name": name, "address": address, "guests": guests, "notes": notes}
    try:
        listing.change(session, actor, property_id, values)
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return form_page(request, session, actor, values, property_id, exc)
    return go(f"/properties/{property_id}")


def property_page(
    request: Request, session: Db, actor: Actor, property_id: int, error: AppError | None = None
) -> HTMLResponse:
    now = utcnow()
    place = listing.get(session, actor, property_id)
    rooms, today = listing.rooms(session, place, now), ist_date(now)
    return render(
        request,
        "property.html",
        error.status if error else 200,
        error=error.code if error else "",
        p=place,
        rooms=rooms,
        to_check=place.status == "WAITING"
        or (place.status == "VERIFIED" and not all(room.checked for room, _, _ in rooms)),
        photos=listing.photo_urls(session, actor, place, now),
        max_photos=listing.MAX_PHOTOS,
        owner=accounts.names(session, [place.owner_id])[place.owner_id],
        owner_phone=accounts.phones(session, [place.owner_id]).get(place.owner_id),
        area=accounts.area_names(session)[place.area_id],
        staff=actor.role != "owner",
        today=today,
        latest=today + service.AHEAD,
    )


@router.get("/properties/{property_id}")
def one_property(
    request: Request, session: Db, actor: CurrentActor, property_id: int
) -> HTMLResponse:
    return property_page(request, session, actor, property_id)


@router.post("/properties/{property_id}")
def change_property(
    request: Request,
    session: Db,
    actor: CurrentActor,
    property_id: int,
    action: Text = "",
    version: Text = "",
    reason: Text = "",
    room_id: Text = "",
    room_name: Text = "",
    beds: Text = "",
    rent: Text = "",
    deposit: Text = "",
    photo_id: Text = "",
    worker_code: Text = "",
    start_date: Text = "",
    photo: Photo = None,
) -> Response:
    now = utcnow()
    try:
        match action:
            case "send":
                listing.send_for_check(session, actor, property_id)
            case "verify" | "refuse":
                if action == "verify":
                    listing.verify(session, actor, property_id, number(version), now)
                else:
                    listing.refuse(session, actor, property_id, reason)
                notify_room_owner.send(property_id)
            case "room":
                data = listing.parse_room(room_name, beds, money(rent), amount(deposit or "0"))
                listing.save_room(session, actor, property_id, number(room_id) or None, data, now)
            case "photo":
                listing.add_photo(session, actor, property_id, photo_bytes(photo), get_storage())
            case "remove_photo":
                listing.remove_photo(session, actor, property_id, number(photo_id), get_storage())
            case "allot":
                stay = service.allot(
                    session, actor, property_id, number(room_id), worker_code,
                    parse_date(start_date), now,
                )  # fmt: skip
                notify_room_worker.send(stay.id)
                notify_room_owner.send(property_id)
                return go(f"/stays/{stay.id}")
            case _:
                raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return property_page(request, session, actor, property_id, exc)
    return go(f"/properties/{property_id}")
