from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


class WorkerSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    full_name: str
    skill: str
    area_id: int
    status: str


class WorkerProfile(WorkerSummary):
    date_of_birth: date | None
    home_state: str
    enrolled_on: date
    status_reason: str | None
    checked_at: datetime | None
    identity_kind: str | None
    aadhaar_last4: str | None


class Decision(BaseModel):
    approve: bool
    identity_kind: str = ""
    aadhaar_last4: str = ""
    reason: str = ""
