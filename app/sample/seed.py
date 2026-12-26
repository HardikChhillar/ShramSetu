"""Load sample data. Safe to run again: existing rows are kept. `python -m app.sample.seed`"""

import random
from datetime import datetime

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.db import session_factory
from app.modules.attendance.models import Shift
from app.modules.auth.models import Area, User, UserArea
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from app.sample import data
from app.sample.billing import seed_billing
from app.sample.gate import seed_gate
from app.sample.housing import seed_housing
from app.sample.insurance import seed_insurance
from app.sample.live import tick
from app.sample.pay import seed_pay
from app.sample.register import seed_register
from app.sample.tickets import seed_tickets
from app.sample.work import seed_work


def seed_users(session: Session) -> None:
    """One demo login per role. The numbers are never messaged: sample data requires fake SMS."""
    area_id = session.scalars(select(Area.id).where(Area.code == data.AREA[0])).one()
    industry_id = session.scalars(select(Industry.id).where(Industry.code == "SAMPLE-I01")).one()
    worker = session.scalars(select(Worker).where(Worker.code == "SAMPLE-W00001")).one()
    for phone, role, name in data.USERS:
        if session.scalar(select(User.id).where(User.phone == phone)) is not None:
            continue
        user = User(phone=phone, role=role, full_name=name, is_sample=True)
        if role == "hr":
            user.industry_id = industry_id
        if role == "worker":
            user.worker_id, user.full_name = worker.id, worker.full_name
        session.add(user)
        session.flush()
        if role == "area_manager":
            session.add(UserArea(user_id=user.id, area_id=area_id))
    session.flush()


def seed_waiting(session: Session) -> None:
    """People waiting in the area manager's queue."""
    area_id = session.scalars(select(Area.id).where(Area.code == data.AREA[0])).one()
    if session.scalar(select(Worker.id).where(Worker.code.startswith("SAMPLE-P"))) is None:
        rows = [
            {
                "area_id": area_id,
                "code": f"SAMPLE-P{n:02}",
                "full_name": name,
                "date_of_birth": born,
                "skill": skill,
                "home_state": state,
                "is_sample": True,
            }
            for n, (name, born, skill, state) in enumerate(data.WAITING, start=1)
        ]
        session.execute(insert(Worker), rows)


def seed(session: Session, now: datetime) -> None:
    code, name, state = data.AREA
    if session.scalar(select(Area.id).where(Area.code == code)) is None:
        area = Area(code=code, name=name, state=state)
        session.add(area)
        session.flush()
        for n, industry_name in enumerate(data.INDUSTRIES):
            industry = Industry(
                area_id=area.id, code=f"SAMPLE-I{n + 1:02}", name=industry_name, is_sample=True
            )
            session.add(industry)
            session.flush()
            for shift_code, (start, end) in data.TIMETABLES[n % len(data.TIMETABLES)].items():
                session.add(
                    Shift(
                        area_id=area.id,
                        industry_id=industry.id,
                        code=shift_code,
                        start_time=start,
                        end_time=end,
                    )
                )
        rng = random.Random("shramsetu-people")
        # Bulk insert, so invented people do not fill the audit log.
        session.execute(
            insert(Worker),
            [
                {
                    "area_id": area.id,
                    "code": f"SAMPLE-W{n + 1:05}",
                    "full_name": f"{rng.choice(data.FIRST)} {rng.choice(data.LAST)}",
                    "skill": rng.choice(data.SKILLS),
                    "home_state": rng.choice(data.HOME_STATES),
                    "is_sample": True,
                    "status": "VERIFIED",
                }
                for n in range(len(data.INDUSTRIES) * data.WORKERS_PER_INDUSTRY)
            ],
        )
    seed_users(session)
    seed_waiting(session)
    area_id = session.scalars(select(Area.id).where(Area.code == code)).one()
    seed_work(session, area_id, state, now)
    tick(session, now)
    seed_housing(session, now)
    seed_tickets(session, now)
    seed_register(session, now)
    seed_pay(session, now)
    seed_billing(session)
    seed_insurance(session, now)
    seed_gate(session, now)


if __name__ == "__main__":
    if not get_settings().sample_data_enabled:
        raise SystemExit("SAMPLE_DATA_ENABLED is off; nothing loaded.")
    with session_factory()() as db:
        seed(db, utcnow())
    print("Sample data is ready.")
