"""Invoices for payroll, admins and the industry they are for."""

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.modules.auth.deps import CurrentActor, Db
from app.modules.billing import service
from app.modules.billing.gst import STATES, amount
from app.modules.industries import service as industries
from app.modules.workers.rules import parse_date
from app.web.account import go
from app.web.demands import number
from app.web.imports import download
from app.web.payroll import month_of
from app.web.render import render

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]


def month_page(
    request: Request, session: Db, actor: Actor, month: date, done: int = 0, error: str = ""
) -> HTMLResponse:
    today = ist_date(utcnow())
    following = (month + timedelta(days=31)).replace(day=1)
    return render(
        request,
        "billing.html",
        409 if error and not done else 200,
        error=error,
        done=done,
        month=month,
        before=(month - timedelta(days=1)).strftime("%Y-%m"),
        after=following.strftime("%Y-%m") if following < today else None,
        bills=service.of_month(session, actor, month, today),
    )


@router.get("/billing")
def month_view(request: Request, session: Db, actor: CurrentActor, month: str = "") -> HTMLResponse:
    return month_page(request, session, actor, month_of(month))


@router.post("/billing")
def issue_many(
    request: Request,
    session: Db,
    actor: CurrentActor,
    month: Text = "",
    runs: Annotated[list[str] | None, Form()] = None,
) -> Response:
    chosen = {}
    for item in runs or []:
        run_id, _, total = item.partition(":")
        chosen[number(run_id)] = total
    try:
        done, problem = service.many(session, actor, chosen, utcnow())
    except AppError as exc:
        if exc.status == 403:
            raise
        session.rollback()
        return month_page(request, session, actor, month_of(month), error=exc.code)
    return month_page(request, session, actor, month_of(month), done, problem or "")


@router.get("/billing/register.csv")
def register(session: Db, actor: CurrentActor, month: str = "") -> Response:
    on = month_of(month)
    return download(service.register(session, actor, on), f"invoices-{on:%Y-%m}.csv")


def preview_page(
    request: Request, session: Db, actor: Actor, run_id: int, error: AppError | None = None
) -> Response:
    bill = service.preview(session, actor, run_id, ist_date(utcnow()))
    if bill.invoice is not None and error is None:
        return go(f"/billing/invoices/{bill.invoice.id}")
    return render(
        request,
        "bill.html",
        error.status if error else 200,
        error=error.code if error else "",
        b=bill,
    )


@router.get("/billing/runs/{run_id}")
def preview(request: Request, session: Db, actor: CurrentActor, run_id: int) -> Response:
    return preview_page(request, session, actor, run_id)


@router.post("/billing/runs/{run_id}")
def issue(
    request: Request, session: Db, actor: CurrentActor, run_id: int, total: Text = ""
) -> Response:
    try:
        invoice = service.issue(session, actor, run_id, total, utcnow())
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return preview_page(request, session, actor, run_id, exc)
    return go(f"/billing/invoices/{invoice.id}")


def rupees_typed(text: str) -> Decimal | None:
    text = re.sub(r"[,₹\s]", "", text)
    return Decimal(text) if re.fullmatch(r"[0-9]{1,11}(\.[0-9]{1,2})?", text) else None


@router.get("/billing/unpaid")
def unpaid(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    found = service.unpaid(session, actor, ist_date(utcnow()))
    return render(
        request,
        "unpaid.html",
        found=found,
        names=industries.names(session, {x.invoice.industry_id for x in found}),
        owed=sum((x.owed for x in found), Decimal(0)),
        late=sum((x.owed for x in found if x.overdue), Decimal(0)),
        within=service.PAY_WITHIN.days,
    )


def invoice_page(
    request: Request, session: Db, actor: Actor, invoice_id: int, error: AppError | None = None
) -> HTMLResponse:
    invoice = service.get(session, actor, invoice_id)
    return render(
        request,
        "invoice.html",
        error.status if error else 200,
        error=error.code if error else "",
        i=invoice,
        balance=service.balance(session, invoice, ist_date(utcnow())),
        today=ist_date(utcnow()),
        supply=STATES[invoice.buyer_gstin[:2]],
    )


@router.get("/billing/invoices/{invoice_id}")
def one_invoice(
    request: Request, session: Db, actor: CurrentActor, invoice_id: int
) -> HTMLResponse:
    return invoice_page(request, session, actor, invoice_id)


@router.post("/billing/invoices/{invoice_id}")
def change_invoice(
    request: Request,
    session: Db,
    actor: CurrentActor,
    invoice_id: int,
    action: Text = "",
    irn: Text = "",
    reason: Text = "",
    kind: Text = "",
    sum_paid: Text = "",
    received_on: Text = "",
    reference: Text = "",
    payment: Text = "",
) -> Response:
    try:
        if action == "payment":
            paid, day = rupees_typed(sum_paid), parse_date(received_on)
            service.add_payment(session, actor, invoice_id, kind, paid, day, reference, utcnow())
        elif action == "remove_payment":
            service.remove_payment(session, actor, invoice_id, number(payment))
        elif action == "irn":
            service.add_irn(session, actor, invoice_id, irn)
        elif action == "cancel":
            service.cancel(session, actor, invoice_id, reason, utcnow())
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return invoice_page(request, session, actor, invoice_id, exc)
    return go(f"/billing/invoices/{invoice_id}")


@router.get("/billing/invoices/{invoice_id}/workers.csv")
def worker_list(session: Db, actor: CurrentActor, invoice_id: int) -> Response:
    content = service.worker_list(session, actor, invoice_id)
    return download(content, f"invoice-{invoice_id}-workers.csv")


@router.get("/invoices")
def own_invoices(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return render(request, "my_invoices.html", invoices=service.latest(session, actor))


# --- our details and the terms, for admins


def seller_page(
    request: Request,
    values: Any,
    error: AppError | None = None,
) -> HTMLResponse:
    return render(
        request,
        "seller.html",
        error.status if error else 200,
        error=error.code if error else "",
        v=values,
    )


@router.get("/billing/seller")
def seller(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return seller_page(request, service.seller(session, actor))


@router.post("/billing/seller")
def save_seller(
    request: Request,
    session: Db,
    actor: CurrentActor,
    legal_name: Text = "",
    address: Text = "",
    gstin: Text = "",
    sac: Text = "",
    needs_irn: Text = "",
) -> Response:
    values = {
        "legal_name": legal_name,
        "address": address,
        "gstin": gstin,
        "sac": sac,
        "needs_irn": needs_irn == "yes",
    }
    try:
        service.save_seller(session, actor, legal_name, address, gstin, sac, needs_irn == "yes")
    except AppError as exc:
        if exc.status == 403:
            raise
        session.rollback()
        return seller_page(request, values, exc)
    return go("/billing")


@router.get("/billing/terms")
def terms_list(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    found = service.all_terms(session, actor)
    names = industries.choices(session, actor)
    return render(request, "terms.html", terms=found, names=names)


def terms_page(
    request: Request,
    session: Db,
    actor: Actor,
    industry_id: int,
    values: Any,
    error: AppError | None = None,
) -> HTMLResponse:
    return render(
        request,
        "terms_form.html",
        error.status if error else 200,
        error=error.code if error else "",
        industry=industries.get(session, actor, industry_id).name,
        v=values,
        standard_fee=service.STANDARD_FEE,
    )


@router.get("/billing/terms/{industry_id}")
def terms_form(
    request: Request, session: Db, actor: CurrentActor, industry_id: int
) -> HTMLResponse:
    found = service.terms_of(session, actor, industry_id)
    return terms_page(request, session, actor, industry_id, found)


@router.post("/billing/terms/{industry_id}")
def save_terms(
    request: Request,
    session: Db,
    actor: CurrentActor,
    industry_id: int,
    legal_name: Text = "",
    address: Text = "",
    gstin: Text = "",
    margin_percent: Text = "",
    worker_fee: Text = "",
) -> Response:
    values = {
        "legal_name": legal_name,
        "address": address,
        "gstin": gstin,
        "margin_percent": margin_percent,
        "worker_fee": worker_fee,
    }
    try:
        actor.require("admin")
        parsed = service.parse_terms(
            legal_name, address, gstin, amount(margin_percent), amount(worker_fee)
        )
        service.save_terms(session, actor, industry_id, parsed)
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return terms_page(request, session, actor, industry_id, values, exc)
    return go("/billing/terms")
