"""Invoices to industries, made from locked wage runs."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import record
from app.core.clock import ist_date
from app.core.config import get_settings
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.core.redact import remove_long_numbers
from app.core.table import safe, to_csv
from app.modules.allocation.compliance import rates_on
from app.modules.billing import repository
from app.modules.billing.gst import Amounts, clean_gstin, financial_year, work_out
from app.modules.billing.models import PAID_BY, BillingTerms, Invoice, InvoicePayment, Seller
from app.modules.industries import service as industries
from app.modules.payroll import service as payroll
from app.modules.payroll.models import WageRun

STANDARD_FEE = Decimal(30)
BATCH_SECONDS = 20


# --- our details and the agreed terms


def seller(session: Session, actor: Actor) -> Seller | None:
    actor.require("admin")
    return repository.seller(session)


def _words(value: str, longest: int, problem: str) -> str:
    value = remove_long_numbers(" ".join(value.split()))
    if not 3 <= len(value) <= longest:
        raise AppError(problem)
    return value


def _gstin(value: str) -> str:
    found = clean_gstin(value)
    if found is None:
        raise AppError("gstin_invalid")
    return found


def save_seller(
    session: Session,
    actor: Actor,
    legal_name: str,
    address: str,
    gstin: str,
    sac: str,
    needs_irn: bool,
) -> None:
    actor.require("admin")
    row = repository.seller(session) or Seller(id=1)
    row.legal_name = _words(legal_name, 160, "name_invalid")
    row.address = _words(address, 300, "address_invalid")
    row.gstin = _gstin(gstin)
    if not re.fullmatch(r"[0-9]{6}", sac.strip()):
        raise AppError("sac_invalid")
    row.sac, row.needs_irn = sac.strip(), needs_irn
    session.add(row)
    session.commit()


def parse_terms(
    legal_name: str, address: str, gstin: str, margin: Decimal | None, fee: Decimal | None
) -> dict[str, Any]:
    if margin is None or not 0 <= margin <= 100:
        raise AppError("margin_invalid")
    if fee is None or not 0 <= fee <= 10_000:
        raise AppError("amount_invalid")
    return {
        "legal_name": _words(legal_name, 160, "name_invalid"),
        "address": _words(address, 300, "address_invalid"),
        "gstin": _gstin(gstin),
        "margin_percent": margin,
        "worker_fee": fee,
    }


def all_terms(session: Session, actor: Actor) -> dict[int, BillingTerms]:
    actor.require("admin")
    return repository.terms(session)


def terms_of(session: Session, actor: Actor, industry_id: int) -> BillingTerms | None:
    actor.require("admin")
    industries.get(session, actor, industry_id)
    return repository.terms_of(session, industry_id)


def save_terms(session: Session, actor: Actor, industry_id: int, values: Mapping[str, Any]) -> None:
    """`values` come from `parse_terms`."""
    actor.require("admin")
    industry = industries.get(session, actor, industry_id)
    row = {"industry_id": industry.id, "area_id": industry.area_id, **values}
    repository.put_terms(session, [row])
    session.commit()


def add_imported(session: Session, rows: Sequence[Mapping[str, Any]]) -> list[int]:
    """For the import, which only admins run. The caller commits."""
    repository.put_terms(session, rows)
    session.flush()
    return [row["industry_id"] for row in rows]


# --- working out


@dataclass(frozen=True)
class Bill:
    """What an invoice would say today. `problem` stops it from being issued."""

    run: WageRun
    industry: str
    terms: BillingTerms | None
    amounts: Amounts | None
    gst_percent: Decimal | None
    problem: str | None
    invoice: Invoice | None


def _bills(session: Session, runs: Sequence[WageRun], today: date) -> list[Bill]:
    names, found = industries.names(session), []
    seller, terms = repository.seller(session), repository.terms(session)
    gst = rates_on(session, today).get("GST")
    costs = payroll.costs(session, [run.id for run in runs])
    invoices = repository.of_runs(session, [run.id for run in runs])
    unverified = get_settings().app_env == "production" and gst and gst.verified_at is None
    for run in runs:
        agreed, cost, problem, amounts = terms.get(run.industry_id), costs.get(run.id), None, None
        if seller is None:
            problem = "seller_missing"
        elif agreed is None:
            problem = "terms_missing"
        elif gst is None or unverified:
            problem = "gst_unverified" if gst else "gst_missing"
        if seller and agreed and gst and cost:
            amounts = work_out(
                *cost,
                agreed.margin_percent,
                agreed.worker_fee,
                gst.percent,
                seller.gstin[:2] == agreed.gstin[:2],
            )
        if problem is None and (amounts is None or amounts.wages < 0 or amounts.taxable <= 0):
            problem = "nothing_to_bill"
        found.append(
            Bill(
                run,
                names[run.industry_id],
                agreed,
                amounts,
                gst.percent if gst else None,
                problem,
                invoices.get(run.id),
            )
        )
    return sorted(found, key=lambda bill: bill.industry)


def of_month(session: Session, actor: Actor, month: date, today: date) -> list[Bill]:
    """Every locked wage run of the month, with its invoice or what one would say."""
    actor.require("payroll", "admin")
    runs, _, _ = payroll.of_month(session, actor, month)
    return _bills(session, [run for run in runs if run.status == "APPROVED"], today)


def preview(session: Session, actor: Actor, run_id: int, today: date) -> Bill:
    actor.require("payroll", "admin")
    run = payroll.get(session, actor, run_id)
    if run.status != "APPROVED":
        raise Conflict("run_not_locked")
    return _bills(session, [run], today)[0]


# --- issuing


def _number(session: Session, prefix: str, today: date) -> str:
    year = financial_year(today)
    return f"{prefix}/{year}/{repository.next_number(session, prefix, year):05}"


def issue(session: Session, actor: Actor, run_id: int, total: str, now: datetime) -> Invoice:
    """`total` is what the person saw: if anything changed since then, they must look again."""
    today = ist_date(now)
    bill = preview(session, actor, run_id, today)
    if bill.invoice is not None:
        raise Conflict("invoice_exists")
    seller = repository.seller(session)
    if bill.problem or not (seller and bill.terms and bill.amounts and bill.gst_percent):
        raise Conflict(bill.problem or "request_failed")
    if str(bill.amounts.total) != total:
        raise Conflict("invoice_changed")
    invoice = Invoice(
        number=_number(session, "SS", today),
        run_id=bill.run.id,
        industry_id=bill.run.industry_id,
        area_id=bill.run.area_id,
        month=bill.run.month,
        issued_on=today,
        issued_by=actor.user_id,
        seller_name=seller.legal_name,
        seller_address=seller.address,
        seller_gstin=seller.gstin,
        buyer_name=bill.terms.legal_name,
        buyer_address=bill.terms.address,
        buyer_gstin=bill.terms.gstin,
        sac=seller.sac,
        margin_percent=bill.terms.margin_percent,
        worker_fee=bill.terms.worker_fee,
        gst_percent=bill.gst_percent,
        needs_irn=seller.needs_irn,
        created_at=now,
        **asdict(bill.amounts),
    )
    session.add(invoice)
    try:
        session.commit()  # with the number, so a failed invoice does not use one up
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("invoice_exists") from exc
    return invoice


def many(
    session: Session, actor: Actor, chosen: Mapping[int, str], now: datetime
) -> tuple[int, str | None]:
    """Issue several, each on its own. Returns how many worked and the first problem."""
    actor.require("payroll", "admin")
    if not chosen:
        raise AppError("sheets_needed")
    done, first, started = 0, None, monotonic()
    for run_id, total in sorted(chosen.items()):
        if monotonic() - started > BATCH_SECONDS:  # a page must answer in time
            return done, first or "more_left"
        try:
            issue(session, actor, run_id, total, now)
            done += 1
        except AppError as exc:
            session.rollback()
            first = first or exc.code
    return done, first


def _own(session: Session, actor: Actor, invoice_id: int) -> Invoice:
    invoice = repository.get(session, actor, invoice_id, lock=True)
    if invoice is None:
        raise NotFound("invoice_not_found")
    return invoice


def cancel(session: Session, actor: Actor, invoice_id: int, reason: str, now: datetime) -> None:
    """A credit note for the whole invoice. The run can then be invoiced again."""
    actor.require("admin")
    invoice = _own(session, actor, invoice_id)
    if invoice.credit_number is not None:
        raise Conflict("invoice_cancelled")
    if repository.payments(session, invoice.id):
        raise Conflict("invoice_has_payments")
    reason = remove_long_numbers(" ".join(reason.split()))[:300]
    if not reason:
        raise AppError("reason_missing")
    today = ist_date(now)
    invoice.credit_number = _number(session, "CN", today)
    invoice.credited_on, invoice.credited_by, invoice.credit_reason = today, actor.user_id, reason
    session.commit()


def add_irn(session: Session, actor: Actor, invoice_id: int, irn: str) -> None:
    """The number from the government's e-invoice portal: first the invoice's, then, once it was
    cancelled, the credit note's."""
    actor.require("payroll", "admin")
    invoice = _own(session, actor, invoice_id)
    irn = re.sub(r"\s", "", irn).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", irn):
        raise AppError("irn_invalid")
    if invoice.irn is None:
        invoice.irn = irn
    elif invoice.credit_number is not None and invoice.credit_irn is None and irn != invoice.irn:
        invoice.credit_irn = irn
    else:
        raise Conflict("irn_there")
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("irn_used") from exc


# --- reading


def get(session: Session, actor: Actor, invoice_id: int) -> Invoice:
    actor.require("payroll", "admin", "hr")
    invoice = repository.get(session, actor, invoice_id)
    if invoice is None:
        raise NotFound("invoice_not_found")
    return invoice


def latest(session: Session, actor: Actor) -> Sequence[Invoice]:
    """An industry's own invoices."""
    actor.require("hr")
    return repository.latest(session, actor, 36)


def by_month(
    session: Session, actor: Actor, since: date, area_id: int | None
) -> dict[date, tuple[int, Decimal, Decimal]]:
    """Invoices that count, their amount before GST, and our margin and fee in it."""
    actor.require("payroll", "admin")
    return repository.by_month(session, actor, since, area_id)


def list_month(session: Session, actor: Actor, month: date) -> Sequence[Invoice]:
    actor.require("payroll", "admin", "hr")
    return repository.of_month(session, actor, month)


# --- files


def worker_list(session: Session, actor: Actor, invoice_id: int) -> bytes:
    """What the wages on an invoice are made of. Shows what the industry pays for a worker, and
    nothing of the worker's own deductions, take-home pay or bank account."""
    invoice = get(session, actor, invoice_id)
    lines = [
        ["worker_code", "name", "paid_days", "overtime_hours", "wages", "employer_epf",
         "employer_esic"]
    ]  # fmt: skip
    for worker, slip in payroll.billed_people(session, invoice.run_id):
        figures = (
            slip.paid_days,
            slip.overtime_hours,
            slip.gross - slip.recovered,
            slip.employer_epf,
            slip.employer_esic,
        )
        lines.append([safe(worker.code), safe(worker.full_name), *map(str, figures)])
    record(session, "export", "invoice_workers", invoice.id, area_id=invoice.area_id)
    session.commit()
    return to_csv(lines)


REGISTER = (
    "taxable", "gst_percent", "cgst", "sgst", "igst", "total",
)  # fmt: skip


def register(session: Session, actor: Actor, month: date) -> bytes:
    """Invoices and credit notes dated in a month, for the accountant and the GST return."""
    actor.require("payroll", "admin")
    last = (month + timedelta(days=31)).replace(day=1) - timedelta(days=1)
    head = ["document", "number", "date", "against_invoice", "customer", "customer_gstin",
            "place_of_supply", "sac", *REGISTER, "irn"]  # fmt: skip
    lines = [head]

    def line(kind: str, number: str, day: date, against: str, item: Invoice, irn: str) -> None:
        amounts = [str(getattr(item, name)) for name in REGISTER]
        lines.append([kind, number, day.isoformat(), against, safe(item.buyer_name),
                      item.buyer_gstin, item.buyer_gstin[:2], item.sac, *amounts, irn])  # fmt: skip

    for item in repository.issued_or_credited(session, month, last):
        if month <= item.issued_on <= last:
            line("INVOICE", item.number, item.issued_on, "", item, item.irn or "")
        if item.credit_number and item.credited_on and month <= item.credited_on <= last:
            line("CREDIT NOTE", item.credit_number, item.credited_on, item.number, item,
                 item.credit_irn or "")  # fmt: skip
    record(session, "export", "invoice_register", month.isoformat())
    session.commit()
    return to_csv(lines)


# --- payments received

# UNVERIFIED: the contracts decide this. Change it when they are signed.
PAY_WITHIN = timedelta(days=30)


@dataclass(frozen=True)
class Balance:
    payments: Sequence[InvoicePayment]
    owed: Decimal
    due_on: date
    overdue: bool


def balance(session: Session, invoice: Invoice, today: date) -> Balance:
    """For an invoice returned by `get`, which checks access."""
    found = repository.payments(session, invoice.id)
    owed = invoice.total - sum((p.amount for p in found), Decimal(0))
    due_on = invoice.issued_on + PAY_WITHIN
    late = owed > 0 and today > due_on and invoice.credit_number is None
    return Balance(found, owed, due_on, late)


def add_payment(
    session: Session,
    actor: Actor,
    invoice_id: int,
    kind: str,
    amount: Decimal | None,
    received_on: date | None,
    reference: str,
    now: datetime,
) -> None:
    actor.require("payroll", "admin")
    invoice = _own(session, actor, invoice_id)
    if invoice.credit_number is not None:
        raise Conflict("invoice_cancelled")
    if kind not in PAID_BY or amount is None or amount <= 0:
        raise AppError("payment_amount")
    if received_on is None or not invoice.issued_on <= received_on <= ist_date(now):
        raise AppError("payment_day")
    if amount > balance(session, invoice, ist_date(now)).owed:
        raise Conflict("payment_too_much")
    reference = remove_long_numbers(" ".join(reference.split()))[:60]
    session.add(
        InvoicePayment(
            invoice_id=invoice.id,
            kind=kind,
            amount=amount,
            received_on=received_on,
            reference=reference,
            added_by=actor.user_id,
            added_at=now,
        )
    )
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("payment_twice") from exc


def remove_payment(session: Session, actor: Actor, invoice_id: int, payment_id: int) -> None:
    """For a typing mistake. The audit log keeps what was removed."""
    actor.require("admin")
    invoice = _own(session, actor, invoice_id)
    found = session.get(InvoicePayment, payment_id)
    if found is None or found.invoice_id != invoice.id:
        raise NotFound("page_not_found")
    session.delete(found)
    session.commit()


@dataclass(frozen=True)
class Unpaid:
    invoice: Invoice
    owed: Decimal
    due_on: date
    overdue: bool


def unpaid(session: Session, actor: Actor, today: date) -> list[Unpaid]:
    actor.require("payroll", "admin")
    return [
        Unpaid(i, owed, i.issued_on + PAY_WITHIN, today > i.issued_on + PAY_WITHIN)
        for i, owed in repository.unpaid(session, actor)
    ]
