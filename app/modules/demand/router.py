from typing import Annotated

from fastapi import APIRouter, Query

from app.core.clock import utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.demand import service
from app.modules.demand.schemas import DemandDetail, DemandInput, DemandView, LineView

router = APIRouter(prefix="/api/v1/demands", tags=["demands"])


@router.post("", status_code=201)
def create(session: Db, actor: CurrentActor, data: DemandInput) -> DemandView:
    demand, _ = service.create(session, actor, data, utcnow())
    return DemandView.model_validate(demand)


@router.get("")
def search(
    session: Db,
    actor: CurrentActor,
    status: str = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> list[DemandView]:
    found, _ = service.search(session, actor, status, page)
    return [DemandView.model_validate(demand) for demand in found]


@router.get("/{demand_id}")
def one(session: Db, actor: CurrentActor, demand_id: int) -> DemandDetail:
    demand = service.get(session, actor, demand_id)
    lines = service.lines(session, [demand.id]).get(demand.id, [])
    return DemandDetail(
        **DemandView.model_validate(demand).model_dump(),
        lines=[LineView.model_validate(line) for line in lines],
    )
