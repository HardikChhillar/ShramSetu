from datetime import date

from fastapi import APIRouter

from app.core.clock import utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.payroll import service
from app.modules.payroll.schemas import OwnPayslip, PayslipView, RunStep, RunView

router = APIRouter(prefix="/api/v1", tags=["payroll"])


@router.get("/payslips/mine")
def own(session: Db, actor: CurrentActor) -> list[OwnPayslip]:
    return [
        OwnPayslip(
            **PayslipView.model_validate(slip).model_dump(),
            month=run.month,
            industry_id=run.industry_id,
        )
        for slip, run in service.own_slips(session, actor)
    ]


@router.get("/wage-runs")
def runs(session: Db, actor: CurrentActor, month: date) -> list[RunView]:
    found, _, _ = service.of_month(session, actor, month.replace(day=1))
    return [RunView.model_validate(run) for run in found]


@router.post("/wage-runs/{run_id}/submit", status_code=204)
def submit(session: Db, actor: CurrentActor, run_id: int, body: RunStep) -> None:
    service.submit(session, actor, run_id, body.version, utcnow())


@router.post("/wage-runs/{run_id}/approve", status_code=204)
def approve(session: Db, actor: CurrentActor, run_id: int, body: RunStep) -> None:
    service.approve(session, actor, run_id, body.version, utcnow())
