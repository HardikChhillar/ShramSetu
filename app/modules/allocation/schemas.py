from datetime import date

from pydantic import BaseModel, ConfigDict


class AssignmentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    worker_id: int
    industry_id: int
    skill: str
    start_date: date
    end_date: date | None
