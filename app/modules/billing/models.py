from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

Money = Numeric(14, 2)
Percent = Numeric(5, 2)


class Seller(Base):
    """Our own details on invoices. One row."""

    __tablename__ = "billing_seller"
    __audited__ = True
    __table_args__ = (
        CheckConstraint("id = 1", name="one_row"),
        CheckConstraint("sac ~ '^[0-9]{6}$'", name="sac"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    legal_name: Mapped[str] = mapped_column(String(160))
    address: Mapped[str] = mapped_column(String(300))
    gstin: Mapped[str] = mapped_column(String(15))
    sac: Mapped[str] = mapped_column(String(6))  # the GST code of the service
    needs_irn: Mapped[bool] = mapped_column(default=True)  # e-invoicing applies to us


class BillingTerms(Base):
    """What was agreed with an industry. A change counts for invoices issued afterwards."""

    __tablename__ = "billing_terms"
    __audited__ = True
    __table_args__ = (
        CheckConstraint("margin_percent BETWEEN 0 AND 100", name="margin"),
        CheckConstraint("worker_fee BETWEEN 0 AND 10000", name="fee"),
    )
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"), primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    legal_name: Mapped[str] = mapped_column(String(160))
    address: Mapped[str] = mapped_column(String(300))
    gstin: Mapped[str] = mapped_column(String(15))
    margin_percent: Mapped[Decimal] = mapped_column(Percent)
    worker_fee: Mapped[Decimal] = mapped_column(Money)  # the industry pays it, never the worker


class InvoiceSeries(Base):
    """The last number given out, by document and financial year, so that none is ever skipped."""

    __tablename__ = "invoice_series"
    prefix: Mapped[str] = mapped_column(String(2), primary_key=True)
    year: Mapped[str] = mapped_column(String(5), primary_key=True)
    last: Mapped[int]


class Invoice(Base):
    """Issued from a locked wage run, with a copy of everything it says. A database trigger refuses
    changes, except to enter the government numbers and to cancel it, once, by a credit note."""

    __tablename__ = "invoice"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(
            "taxable = wages + employer_epf + employer_esic + margin + fee", name="taxable"
        ),
        CheckConstraint("total = taxable + cgst + sgst + igst", name="total"),
        CheckConstraint("cgst = sgst AND (igst = 0 OR cgst = 0)", name="tax"),
        CheckConstraint("taxable > 0 AND wages >= 0", name="positive"),
        CheckConstraint(
            "num_nulls(credit_number, credited_on, credited_by, credit_reason) IN (0, 4)",
            name="credit",
        ),
        CheckConstraint("credit_irn IS NULL OR credit_number IS NOT NULL", name="credit_irn"),
        Index(
            "uq_invoice_run",
            "run_id",
            unique=True,
            postgresql_where=text("credit_number IS NULL"),
        ),
        Index("ix_invoice_month", "month"),
        Index("ix_invoice_industry", "industry_id", "month"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(16), unique=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("wage_run.id"))
    industry_id: Mapped[int] = mapped_column(ForeignKey("industry.id"))
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"))
    month: Mapped[date]
    issued_on: Mapped[date]
    issued_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    seller_name: Mapped[str] = mapped_column(String(160))
    seller_address: Mapped[str] = mapped_column(String(300))
    seller_gstin: Mapped[str] = mapped_column(String(15))
    buyer_name: Mapped[str] = mapped_column(String(160))
    buyer_address: Mapped[str] = mapped_column(String(300))
    buyer_gstin: Mapped[str] = mapped_column(String(15))
    sac: Mapped[str] = mapped_column(String(6))
    margin_percent: Mapped[Decimal] = mapped_column(Percent)
    worker_fee: Mapped[Decimal] = mapped_column(Money)
    gst_percent: Mapped[Decimal] = mapped_column(Percent)
    people: Mapped[int]  # with at least one paid day
    wages: Mapped[Decimal] = mapped_column(Money)
    employer_epf: Mapped[Decimal] = mapped_column(Money)
    employer_esic: Mapped[Decimal] = mapped_column(Money)
    margin: Mapped[Decimal] = mapped_column(Money)
    fee: Mapped[Decimal] = mapped_column(Money)
    taxable: Mapped[Decimal] = mapped_column(Money)
    cgst: Mapped[Decimal] = mapped_column(Money)
    sgst: Mapped[Decimal] = mapped_column(Money)
    igst: Mapped[Decimal] = mapped_column(Money)
    total: Mapped[Decimal] = mapped_column(Money)
    needs_irn: Mapped[bool]
    irn: Mapped[str | None] = mapped_column(String(64), unique=True)
    credit_number: Mapped[str | None] = mapped_column(String(16), unique=True)
    credited_on: Mapped[date | None]
    credited_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    credit_reason: Mapped[str | None] = mapped_column(String(300))
    credit_irn: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


PAID_BY = ("BANK", "TDS")


class InvoicePayment(Base):
    """Money received for an invoice, or tax the customer kept back and paid for us (TDS). Typed in
    by our staff: the app never moves money."""

    __tablename__ = "invoice_payment"
    __audited__ = True
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint(f"kind IN {PAID_BY}", name="kind"),
        # The same line entered twice, for example by a double tap.
        UniqueConstraint("invoice_id", "kind", "received_on", "amount", "reference"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoice.id"))
    kind: Mapped[str] = mapped_column(String(4))
    amount: Mapped[Decimal] = mapped_column(Money)
    received_on: Mapped[date]
    reference: Mapped[str] = mapped_column(String(60))
    added_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
