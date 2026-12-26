"""Invented policies: one for everyone, one for the demo HR's industry that ends soon, and one of
the demo worker that ends within a week."""

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.modules.auth.models import User
from app.modules.industries.models import Industry
from app.modules.insurance.models import InsurancePolicy
from app.modules.workers.models import Worker


def seed_insurance(session: Session, now: datetime) -> None:
    if session.scalar(select(InsurancePolicy.id).limit(1)) is not None:
        return
    users = {u.role: u for u in session.scalars(select(User).where(User.is_sample))}
    industry = session.get_one(Industry, users["hr"].industry_id)
    worker = session.get_one(Worker, users["worker"].worker_id)
    if worker.date_of_birth is None:
        worker.date_of_birth = date(1996, 6, 12)  # so that scheme rules about age can be tried
    today = ist_date(now)
    for number, kind, left, area_id, industry_id, worker_id in [
        ("SAMPLE-EC-1", "COMPENSATION", 160, None, None, None),
        ("SAMPLE-GPA-7", "ACCIDENT", 20, industry.area_id, industry.id, None),
        ("SAMPLE-L-301", "LIFE", 5, worker.area_id, None, worker.id),
    ]:
        end = today + timedelta(days=left)
        session.add(
            InsurancePolicy(
                area_id=area_id,
                industry_id=industry_id,
                worker_id=worker_id,
                kind=kind,
                insurer="Sample Insurance Company",
                number=number,
                claim_phone="1800 000 0000",
                valid_from=end - timedelta(days=364),
                valid_to=end,
            )
        )
    session.commit()
