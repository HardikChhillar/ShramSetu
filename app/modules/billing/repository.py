from collections.abc import Collection, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, false, func, or_, select
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.billing.models import (
    BillingTerms,
    Invoice,
    InvoicePayment,
    InvoiceSeries,
    Seller,
)


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """An industry sees its own, once the government number is there if one is needed."""
    if actor.role in ("payroll", "admin"):
        return []
    if actor.role == "hr":
        return [
            Invoice.industry_id == actor.industry_id,
            or_(Invoice.irn.is_not(None), Invoice.needs_irn.is_(False)),
        ]
    return [false()]


def seller(session: Session) -> Seller | None:
    return session.get(Seller, 1)


def terms(session: Session) -> dict[int, BillingTerms]:
    return {row.industry_id: row for row in session.scalars(select(BillingTerms))}


def terms_of(session: Session, industry_id: int) -> BillingTerms | None:
    return session.get(BillingTerms, industry_id)


def get(session: Session, actor: Actor, invoice_id: int, lock: bool = False) -> Invoice | None:
    query = select(Invoice).where(Invoice.id == invoice_id, *visible(actor))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def of_runs(session: Session, run_ids: Collection[int]) -> dict[int, Invoice]:
    """The invoice that counts, by run."""
    rows = session.scalars(
        select(Invoice).where(Invoice.run_id.in_(run_ids), Invoice.credit_number.is_(None))
    )
    return {row.run_id: row for row in rows}


def of_month(session: Session, actor: Actor, month: date) -> Sequence[Invoice]:
    return session.scalars(
        select(Invoice).where(Invoice.month == month, *visible(actor)).order_by(Invoice.id)
    ).all()


def by_month(
    session: Session, actor: Actor, since: date, area_id: int | None
) -> dict[date, tuple[int, Decimal, Decimal]]:
    """Invoices that count, their amount before GST, and our margin and fee in it."""
    query = (
        select(
            Invoice.month,
            func.count(),
            func.sum(Invoice.taxable),
            func.sum(Invoice.margin + Invoice.fee),
        )
        .where(Invoice.credit_number.is_(None), Invoice.month >= since, *visible(actor))
        .group_by(Invoice.month)
    )
    if area_id is not None:
        query = query.where(Invoice.area_id == area_id)
    return {month: (count, value, own) for month, count, value, own in session.execute(query)}


def issued_or_credited(session: Session, first: date, last: date) -> Sequence[Invoice]:
    dates = or_(Invoice.issued_on.between(first, last), Invoice.credited_on.between(first, last))
    return session.scalars(select(Invoice).where(dates).order_by(Invoice.id)).all()


def latest(session: Session, actor: Actor, limit: int) -> Sequence[Invoice]:
    return session.scalars(
        select(Invoice)
        .where(*visible(actor))
        .order_by(Invoice.month.desc(), Invoice.id.desc())
        .limit(limit)
    ).all()


def next_number(session: Session, prefix: str, year: str) -> int:
    """Holds the series until the caller commits, so numbers follow each other without a gap."""
    query = upsert(InvoiceSeries).values(prefix=prefix, year=year, last=1)
    return session.scalars(
        query.on_conflict_do_update(
            index_elements=["prefix", "year"], set_={"last": InvoiceSeries.last + 1}
        ).returning(InvoiceSeries.last)
    ).one()


def put_terms(session: Session, rows: Sequence[Mapping[str, Any]]) -> None:
    for row in rows:
        session.merge(BillingTerms(**row))


# --- payments


def payments(session: Session, invoice_id: int) -> Sequence[InvoicePayment]:
    return session.scalars(
        select(InvoicePayment)
        .where(InvoicePayment.invoice_id == invoice_id)
        .order_by(InvoicePayment.received_on, InvoicePayment.id)
    ).all()


def received(session: Session, invoice_ids: Collection[int]) -> dict[int, Decimal]:
    rows = session.execute(
        select(InvoicePayment.invoice_id, func.sum(InvoicePayment.amount))
        .where(InvoicePayment.invoice_id.in_(invoice_ids))
        .group_by(InvoicePayment.invoice_id)
    )
    return {invoice_id: amount for invoice_id, amount in rows}


def unpaid(session: Session, actor: Actor) -> list[tuple[Invoice, Decimal]]:
    """Invoices that count and are not fully paid, with what is still owed, oldest first."""
    paid = (
        select(InvoicePayment.invoice_id, func.sum(InvoicePayment.amount).label("amount"))
        .group_by(InvoicePayment.invoice_id)
        .subquery()
    )
    owed = Invoice.total - func.coalesce(paid.c.amount, 0)
    rows = session.execute(
        select(Invoice, owed)
        .outerjoin(paid, paid.c.invoice_id == Invoice.id)
        .where(Invoice.credit_number.is_(None), owed > 0, *visible(actor))
        .order_by(Invoice.issued_on, Invoice.id)
    )
    return [(invoice, amount) for invoice, amount in rows]
