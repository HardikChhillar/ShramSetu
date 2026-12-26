"""All key numbers of a role on one page."""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from app.core.clock import utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.dashboard import service
from app.web.demands import number
from app.web.render import render

router = APIRouter(include_in_schema=False)


@router.get("/overview")
def overview(
    request: Request,
    session: Db,
    actor: CurrentActor,
    area: str = "",
    sort: str = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> HTMLResponse:
    sort = sort if sort in service.SORTS else service.SORTS[0]
    now, chosen = utcnow(), number(area) if area else None
    found = service.overview(session, actor, chosen, sort, now)
    start = (page - 1) * service.PAGE
    return render(
        request,
        "overview.html",
        o=found,
        rows=found.industries[start : start + service.PAGE],
        more=len(found.industries) > start + service.PAGE,
        page=page,
        area=chosen,
        areas=service.areas(session, actor),
        sort=sort,
        sorts=service.SORTS,
        as_of=now,
    )
