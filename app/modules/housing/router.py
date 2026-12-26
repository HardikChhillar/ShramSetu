from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query

from app.core.clock import utcnow
from app.jobs import notify_room_owner
from app.modules.auth.deps import CurrentActor, Db
from app.modules.housing import service
from app.modules.housing.schemas import (
    Offer,
    OfferDetail,
    RoomView,
    StayDetail,
    StayRequest,
    StaySummary,
)
from app.modules.housing.service import StayView

router = APIRouter(prefix="/api/v1", tags=["housing"])
Page = Annotated[int, Query(ge=1, le=100_000)]


@router.get("/rooms")
def offers(
    session: Db,
    actor: CurrentActor,
    max_rent: Decimal | None = None,
    guests: str = "",
    page: Page = 1,
) -> list[Offer]:
    found, _ = service.offers(session, actor, max_rent, guests, page, utcnow())
    return [
        Offer(
            id=place.id,
            name=place.name,
            address=place.address,
            guests=place.guests,
            rent_from=rent,
            free_beds=beds,
        )
        for place, rent, beds in found
    ]


@router.get("/rooms/{property_id}")
def offer(session: Db, actor: CurrentActor, property_id: int) -> OfferDetail:
    place, rooms = service.offer(session, actor, property_id, utcnow())
    return OfferDetail(
        id=place.id,
        name=place.name,
        address=place.address,
        guests=place.guests,
        notes=place.notes,
        rooms=[
            RoomView(
                id=room.id,
                name=room.name,
                rent=room.rent,
                deposit=room.deposit,
                beds=beds,
                free_beds=free,
            )
            for room, beds, free in rooms
        ],
    )


def detail(view: StayView) -> StayDetail:
    return StayDetail(
        **StaySummary.model_validate(view.stay).model_dump(),
        property=view.place.name,
        room=view.room.name,
        bed=view.bed.number if view.bed else None,
        worker=view.worker.full_name if view.worker else None,
        worker_phone=view.worker_phone,
        owner=view.owner,
        owner_phone=view.owner_phone,
    )


@router.get("/stays")
def stays(session: Db, actor: CurrentActor, group: str = "", page: Page = 1) -> list[StayDetail]:
    found, _ = service.search(session, actor, group, page)
    return [detail(view) for view in found]


@router.get("/stays/{stay_id}")
def stay(session: Db, actor: CurrentActor, stay_id: int) -> StayDetail:
    return detail(service.get(session, actor, stay_id))


@router.post("/stays", status_code=201)
def request(session: Db, actor: CurrentActor, body: StayRequest) -> StaySummary:
    found, new = service.request(session, actor, body.room_id, body.start_date, utcnow())
    if new:
        notify_room_owner.send(found.property_id)
    return StaySummary.model_validate(found)
