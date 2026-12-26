from fastapi import APIRouter

from app.core.clock import utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.dashboard import service
from app.modules.dashboard.schemas import FigureView, OverviewView

router = APIRouter(prefix="/api/v1", tags=["dashboard"])


@router.get("/headline")
def headline(session: Db, actor: CurrentActor) -> list[FigureView]:
    return [FigureView.model_validate(f) for f in service.headline(session, actor, utcnow())]


@router.get("/overview")
def overview(
    session: Db, actor: CurrentActor, area: int | None = None, sort: str = "places"
) -> OverviewView:
    return OverviewView.model_validate(service.overview(session, actor, area, sort, utcnow()))
