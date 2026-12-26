from typing import Annotated

from fastapi import APIRouter, Query

from app.core.clock import ist_date, utcnow
from app.modules.allocation import service
from app.modules.allocation.schemas import AssignmentView
from app.modules.auth.deps import CurrentActor, Db

router = APIRouter(prefix="/api/v1/assignments", tags=["assignments"])


@router.get("")
def search(
    session: Db,
    actor: CurrentActor,
    q: str = "",
    industry: int | None = None,
    ended: bool = False,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> list[AssignmentView]:
    today = ist_date(utcnow())
    found, _ = service.search(session, actor, today, q, industry, ended, page)
    return [AssignmentView.model_validate(assignment) for assignment in found]


@router.get("/{assignment_id}")
def one(session: Db, actor: CurrentActor, assignment_id: int) -> AssignmentView:
    return AssignmentView.model_validate(service.get(session, actor, assignment_id))
