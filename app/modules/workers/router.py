from typing import Annotated

from fastapi import APIRouter, Query

from app.core.clock import utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.workers import service
from app.modules.workers.schemas import Decision, WorkerProfile, WorkerSummary

router = APIRouter(prefix="/api/v1/workers", tags=["workers"])


@router.get("")
def search(
    session: Db,
    actor: CurrentActor,
    q: str = "",
    status: str = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> list[WorkerSummary]:
    found, _ = service.search(session, actor, q, status, page)
    return [WorkerSummary.model_validate(worker) for worker in found]


@router.get("/{worker_id}")
def profile(session: Db, actor: CurrentActor, worker_id: int) -> WorkerProfile:
    return WorkerProfile.model_validate(service.get(session, actor, worker_id))


@router.post("/{worker_id}/decision", status_code=204)
def decide(session: Db, actor: CurrentActor, worker_id: int, body: Decision) -> None:
    service.decide(session, actor, worker_id, body, utcnow())
