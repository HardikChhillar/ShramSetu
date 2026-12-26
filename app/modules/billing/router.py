from datetime import date

from fastapi import APIRouter

from app.core.clock import utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.billing import service
from app.modules.billing.schemas import InvoiceView, IssueStep

router = APIRouter(prefix="/api/v1", tags=["billing"])


@router.get("/invoices")
def invoices(session: Db, actor: CurrentActor, month: date) -> list[InvoiceView]:
    found = service.list_month(session, actor, month.replace(day=1))
    return [InvoiceView.model_validate(item) for item in found]


@router.get("/invoices/{invoice_id}")
def invoice(session: Db, actor: CurrentActor, invoice_id: int) -> InvoiceView:
    return InvoiceView.model_validate(service.get(session, actor, invoice_id))


@router.post("/wage-runs/{run_id}/invoice", status_code=201)
def issue(session: Db, actor: CurrentActor, run_id: int, body: IssueStep) -> InvoiceView:
    return InvoiceView.model_validate(service.issue(session, actor, run_id, body.total, utcnow()))
