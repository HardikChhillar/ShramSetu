from typing import Annotated

from fastapi import APIRouter, Query

from app.core.clock import utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.insurance import service
from app.modules.insurance.schemas import PolicyOut
from app.modules.insurance.service import PolicyView

router = APIRouter(prefix="/api/v1", tags=["insurance"])


def shown(view: PolicyView) -> PolicyOut:
    p = view.policy
    return PolicyOut(
        id=p.id,
        kind=p.kind,
        insurer=p.insurer,
        number=p.number,
        claim_phone=p.claim_phone,
        valid_from=p.valid_from,
        valid_to=p.valid_to,
        state=view.state,
        covers=view.covers,
        industry=view.industry,
        worker=view.worker,
    )


@router.get("/insurance")
def policies(
    session: Db,
    actor: CurrentActor,
    ending: bool = False,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> list[PolicyOut]:
    """Workers get what covers them today; staff get what they manage."""
    if actor.role == "worker":
        return [shown(view) for view in service.own_cover(session, actor, utcnow())]
    found, _ = service.search(session, actor, ending, "", page, utcnow())
    return [shown(view) for view in found]


@router.get("/insurance/{policy_id}")
def policy(session: Db, actor: CurrentActor, policy_id: int) -> PolicyOut:
    return shown(service.get(session, actor, policy_id, utcnow()))
