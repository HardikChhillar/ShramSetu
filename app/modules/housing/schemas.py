from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class Offer(BaseModel):
    id: int
    name: str
    address: str
    guests: str
    rent_from: Decimal
    free_beds: int


class RoomView(BaseModel):
    id: int
    name: str
    rent: Decimal
    deposit: Decimal
    beds: int
    free_beds: int


class OfferDetail(BaseModel):
    id: int
    name: str
    address: str
    guests: str
    notes: str
    rooms: list[RoomView]


class StaySummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    property_id: int
    room_id: int
    status: str
    rent: Decimal
    deposit: Decimal
    start_date: date
    end_date: date | None


class StayDetail(StaySummary):
    property: str
    room: str
    bed: int | None
    worker: str | None  # empty until the booking is confirmed
    worker_phone: str | None
    owner: str | None
    owner_phone: str | None


class StayRequest(BaseModel):
    room_id: int
    start_date: date
