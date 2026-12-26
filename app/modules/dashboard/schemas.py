from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class _Read(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class FigureView(_Read):
    key: str
    value: int | Decimal | None
    unit: str
    of: int | None
    sources: tuple[int, int] | None


class DayView(_Read):
    day: date
    due: int
    worked: Decimal
    percent: Decimal | None


class RowView(_Read):
    id: int
    name: str
    people: int
    places: int
    percent: Decimal | None
    late: int


class MonthView(_Read):
    month: date
    people: int
    gross: Decimal
    net: Decimal
    invoices: int
    invoiced: Decimal
    own: Decimal


class OverviewView(_Read):
    figures: list[FigureView]
    days: list[DayView]
    areas: list[RowView]
    industries: list[RowView]
    months: list[MonthView]
