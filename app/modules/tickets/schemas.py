from datetime import datetime

from pydantic import BaseModel, ConfigDict


class TicketInput(BaseModel):
    kind: str
    category: str
    details: str = ""
    about_staff: bool = False
    client_key: str


class TicketSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    category: str
    status: str
    details: str
    created_at: datetime
    due_at: datetime


class EventView(BaseModel):
    at: datetime
    who: str | None  # a name for staff; None means "our staff" or the system
    kind: str
    text: str
    for_worker: bool


class Created(BaseModel):
    id: int
