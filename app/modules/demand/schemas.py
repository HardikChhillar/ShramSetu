from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class LineInput(BaseModel):
    skill: str = ""
    quantity: int = 0
    monthly_wage: Decimal | None = None


class DemandInput(BaseModel):
    industry_id: int | None = None  # for our staff; HR always asks for their own industry
    start_date: date | None = None
    end_date: date | None = None
    core_activity: bool | None = None
    core_reason: str = ""
    core_note: str = ""
    note: str = ""
    line: LineInput = LineInput()
    client_key: str = ""


class LineView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    skill: str
    wage_class: str
    quantity: int
    monthly_wage: Decimal
    filled: int


class DemandView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    industry_id: int
    status: str
    start_date: date
    end_date: date | None
    replaces_assignment_id: int | None


class DemandDetail(DemandView):
    lines: list[LineView]
