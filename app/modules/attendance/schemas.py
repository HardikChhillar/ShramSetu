from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Phase = Literal["UPCOMING", "ON_NOW", "ENDED"]
PersonStatus = Literal["EXPECTED", "NOT_ARRIVED", "ON_SITE", "LEFT", "ABSENT"]


class ShiftCard(BaseModel):
    shift_id: int
    industry_id: int
    industry: str
    code: str
    work_date: date
    starts_at: datetime
    ends_at: datetime
    phase: Phase
    rostered: int
    on_site: int
    left: int
    late: int
    missing: int  # shift has started and there is no punch-in


class Board(BaseModel):
    as_of: datetime
    on_site: int
    missing: int
    late: int
    upcoming: int
    shifts: list[ShiftCard]


class Person(BaseModel):
    roster_id: int
    worker_code: str
    name: str
    skill: str
    status: PersonStatus
    late: bool
    in_at: datetime | None
    out_at: datetime | None
    moved: bool
    can_move: bool


class MoveTarget(BaseModel):
    shift_id: int
    code: str
    starts_at: datetime
    ends_at: datetime


class ShiftPeople(BaseModel):
    shift: ShiftCard
    people: list[Person]
    move_targets: list[MoveTarget]


class OwnShift(BaseModel):
    industry: str
    code: str
    work_date: date
    starts_at: datetime
    ends_at: datetime
    phase: Phase


class MoveRequest(BaseModel):
    shift_id: int


class MarkInput(BaseModel):
    worker_id: int
    status: str  # empty takes the person off this shift
    overtime: Decimal = Decimal(0)


class SheetInput(BaseModel):
    marks: list[MarkInput] = Field(max_length=2000)


class SheetView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    industry_id: int
    shift_id: int
    work_date: date
    status: str
    version: int
    note: str | None


class SheetChoice(BaseModel):
    id: int
    version: int


class ApprovalInput(BaseModel):
    sheets: list[SheetChoice] = Field(max_length=100)


class ApprovalResult(BaseModel):
    approved: int
    problem: str | None  # the first reason why another one was left


class OwnDay(BaseModel):
    work_date: date
    status: str | None  # empty when nobody entered the day
    overtime: Decimal
    approved: bool
    dispute: str | None


class OwnMonth(BaseModel):
    worked: Decimal
    overtime: Decimal
    days: list[OwnDay]


class DisputeInput(BaseModel):
    claim: str
    note: str = ""
