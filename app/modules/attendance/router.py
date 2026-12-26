from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query

from app.core.clock import ist_date, utcnow
from app.modules.attendance import register, service
from app.modules.attendance.schemas import (
    ApprovalInput,
    ApprovalResult,
    Board,
    DisputeInput,
    MoveRequest,
    OwnDay,
    OwnMonth,
    OwnShift,
    SheetInput,
    SheetView,
    ShiftPeople,
)
from app.modules.auth.deps import CurrentActor, Db

router = APIRouter(prefix="/api/v1", tags=["shifts"])


@router.get("/shifts/live")
def live(session: Db, actor: CurrentActor, industry_id: int | None = None) -> Board:
    return service.live_board(session, actor, utcnow(), industry_id)


@router.get("/shifts/mine")
def mine(session: Db, actor: CurrentActor) -> list[OwnShift]:
    return service.own_shifts(session, actor, utcnow())


@router.get("/shifts/{shift_id}/{work_date}")
def people(session: Db, actor: CurrentActor, shift_id: int, work_date: date) -> ShiftPeople:
    return service.shift_people(session, actor, shift_id, work_date, utcnow())


@router.post("/roster/{roster_id}/move", status_code=204)
def move(session: Db, actor: CurrentActor, roster_id: int, body: MoveRequest) -> None:
    service.move_worker(session, actor, roster_id, body.shift_id, utcnow())


@router.get("/attendance/mine")
def own_days(session: Db, actor: CurrentActor, month: date | None = None) -> OwnMonth:
    now = utcnow()
    found = register.own_month(session, actor, month or ist_date(now), now)
    return OwnMonth(
        worked=found.worked,
        overtime=found.overtime,
        days=[
            OwnDay(
                work_date=day.work_date,
                status=day.mark.status if day.mark else None,
                overtime=day.mark.overtime if day.mark else Decimal(0),
                approved=day.approved,
                dispute=day.dispute.status if day.dispute else None,
            )
            for day in found.days
        ],
    )


@router.post("/attendance/mine/{work_date}/dispute", status_code=204)
def dispute(session: Db, actor: CurrentActor, work_date: date, body: DisputeInput) -> None:
    register.dispute(session, actor, work_date, body.claim, body.note, utcnow())


@router.get("/attendance/sheets")
def sheets(
    session: Db,
    actor: CurrentActor,
    status: str = "SUBMITTED",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> list[SheetView]:
    found, _ = register.queue(session, actor, status, page)
    return [SheetView.model_validate(sheet) for sheet in found]


@router.put("/attendance/sheets/{shift_id}/{work_date}", status_code=204)
def send(
    session: Db, actor: CurrentActor, shift_id: int, work_date: date, body: SheetInput
) -> None:
    marks = {
        m.worker_id: register.mark(m.status, str(m.overtime)) if m.status else None
        for m in body.marks
    }
    register.send(session, actor, shift_id, work_date, marks, utcnow())


@router.post("/attendance/approve")
def approve(session: Db, actor: CurrentActor, body: ApprovalInput) -> ApprovalResult:
    chosen = {sheet.id: sheet.version for sheet in body.sheets}
    approved, problem = register.approve(session, actor, chosen, utcnow())
    return ApprovalResult(approved=approved, problem=problem)
