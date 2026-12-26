"""Sample jobs, free workers, licences and demands. Added once."""

import random
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.permissions import Actor
from app.modules.allocation import service as allocation
from app.modules.allocation.compliance import WageRules
from app.modules.allocation.models import Assignment, AssignmentWage, Licence
from app.modules.auth.models import User
from app.modules.demand import service as demands
from app.modules.demand.models import Demand
from app.modules.demand.schemas import DemandInput, LineInput
from app.modules.demand.service import usual_class
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from app.sample import data

FREE = 40


def seed_free_workers(session: Session, area_id: int) -> None:
    """Verified people without a job, so that there is someone to assign."""
    if session.scalar(select(Worker.id).where(Worker.code.startswith("SAMPLE-F")).limit(1)):
        return
    rng = random.Random("shramsetu-free")
    session.execute(
        insert(Worker),
        [
            {
                "area_id": area_id,
                "code": f"SAMPLE-F{n + 1:03}",
                "full_name": f"{rng.choice(data.FIRST)} {rng.choice(data.LAST)}",
                "skill": data.SKILLS[n % len(data.SKILLS)],
                "home_state": rng.choice(data.HOME_STATES),
                "is_sample": True,
                "status": "VERIFIED",
            }
            for n in range(FREE)
        ],
    )


def seed_jobs(session: Session, area_id: int, now: datetime) -> None:
    """Everyone on the sample rosters works at the industry of their roster."""
    people = session.scalars(
        select(Worker).where(Worker.code.startswith("SAMPLE-W")).order_by(Worker.code)
    ).all()
    if session.scalar(select(Assignment.id).where(Assignment.worker_id == people[0].id).limit(1)):
        return
    industries = session.scalars(
        select(Industry.id).where(Industry.is_sample).order_by(Industry.code)
    ).all()
    rules, today = WageRules(session), ist_date(now)
    start = today - timedelta(days=120)
    ids = session.scalars(
        insert(Assignment).returning(Assignment.id, sort_by_parameter_order=True),
        [
            {
                "area_id": area_id,
                "industry_id": industries[n % len(industries)],
                "worker_id": person.id,
                "skill": person.skill,
                "wage_class": usual_class(person.skill),
                "start_date": start,
                "created_at": now,
            }
            for n, person in enumerate(people)
        ],
    ).all()
    wages = []
    for assignment_id, person in zip(ids, people, strict=True):
        row = rules.check(area_id, usual_class(person.skill), Decimal(10**6), today)
        wages.append(
            {
                "assignment_id": assignment_id,
                "from_date": start,
                "monthly": row.monthly + 500 * (person.id % 4),
                "minimum_wage_id": row.id,
            }
        )
    session.execute(insert(AssignmentWage), wages)


def seed_licence(session: Session, state: str, today: date) -> None:
    if session.scalar(select(Licence.id).limit(1)) is None:
        session.add(
            Licence(
                state=state,
                number="SAMPLE-LICENCE-1",
                worker_limit=1300,
                valid_from=today - timedelta(days=320),
                valid_to=today + timedelta(days=45),
            )
        )


def seed_demands(session: Session, area_id: int, now: datetime) -> None:
    if session.scalar(select(Demand.id).limit(1)) is not None:
        return
    users = {u.role: u for u in session.scalars(select(User).where(User.is_sample))}
    hr = Actor(users["hr"].id, "HR", "hr", industry_id=users["hr"].industry_id)
    staff = Actor(users["area_manager"].id, "Manager", "area_manager", frozenset([area_id]))
    today = ist_date(now)

    def ask(skill: str, quantity: int, wage: str, days: int) -> int:
        line = LineInput(skill=skill, quantity=quantity, monthly_wage=Decimal(wage))
        request = DemandInput(
            start_date=today + timedelta(days=days),
            core_activity=False,
            line=line,
            client_key=str(uuid.uuid4()),
        )
        demand, _ = demands.create(session, hr, request, now)
        demands.submit(session, hr, demand.id, now)
        return demand.id

    ask("loader", 6, "7900", 7)
    started = ask("helper", 5, "8000", 1)
    demands.accept(session, staff, started, now)
    [line] = demands.lines(session, [started])[started]
    _, _, people, _ = allocation.candidates(session, staff, line.id, "", now)
    chosen = [person.id for person in people[:2]]
    allocation.assign(session, staff, line.id, chosen, today + timedelta(days=1), now)


def seed_work(session: Session, area_id: int, state: str, now: datetime) -> None:
    seed_free_workers(session, area_id)
    seed_jobs(session, area_id, now)
    seed_licence(session, state, ist_date(now))
    session.commit()
    seed_demands(session, area_id, now)
