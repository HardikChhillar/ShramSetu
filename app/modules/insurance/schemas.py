from datetime import date

from pydantic import BaseModel


class PolicyOut(BaseModel):
    id: int
    kind: str
    insurer: str
    number: str
    claim_phone: str
    valid_from: date
    valid_to: date
    state: str
    covers: str
    industry: str | None
    worker: str | None
