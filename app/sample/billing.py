"""Invented billing details. The GST numbers have the right shape but belong to nobody."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.billing.gst import check_digit
from app.modules.billing.models import BillingTerms, Seller
from app.modules.industries.models import Industry


def fake_gstin(state: str, number: int) -> str:
    first = f"{state}AAAAA{number:04}A1Z"
    return first + check_digit(first)


def seed_billing(session: Session) -> None:
    if session.get(Seller, 1) is not None:
        return
    session.add(
        Seller(
            id=1,
            legal_name="ShramSetu (sample)",
            address="Sample address, Neemrana, Rajasthan",
            gstin=fake_gstin("08", 0),
            sac="998513",
            needs_irn=False,
        )
    )
    places = session.scalars(select(Industry).where(Industry.is_sample).order_by(Industry.id)).all()
    # The last one has no details yet, and the second is registered in Haryana.
    for n, place in enumerate(places[:-1], start=1):
        session.add(
            BillingTerms(
                industry_id=place.id,
                area_id=place.area_id,
                legal_name=f"{place.name} (sample)",
                address=f"Plot {n}, Sample Industrial Area",
                gstin=fake_gstin("06" if n == 2 else "08", n),
                margin_percent=Decimal(8),
                worker_fee=Decimal(30),
            )
        )
    session.commit()
