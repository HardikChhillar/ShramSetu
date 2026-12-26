from collections.abc import Collection, Mapping, Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    ColumnElement,
    Date,
    Select,
    Subquery,
    and_,
    case,
    false,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.allocation.models import (
    Assignment,
    AssignmentWage,
    ContributionRate,
    Licence,
    MinimumWage,
    StatutoryLimit,
)


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [Assignment.area_id.in_(actor.area_ids)]
    if actor.role == "hr":
        return [Assignment.industry_id == actor.industry_id]
    if actor.role == "worker" and actor.worker_id is not None:
        return [Assignment.worker_id == actor.worker_id]
    return [false()]


def on_day(day: date) -> ColumnElement[bool]:
    return and_(
        ~Assignment.cancelled,
        Assignment.start_date <= day,
        or_(Assignment.end_date.is_(None), Assignment.end_date >= day),
    )


def wages_on(day: date) -> Subquery:
    """The wage of every assignment on a day, read once instead of once per assignment."""
    return (
        select(AssignmentWage.assignment_id, AssignmentWage.monthly)
        .distinct(AssignmentWage.assignment_id)
        .where(AssignmentWage.from_date <= day)
        .order_by(AssignmentWage.assignment_id, AssignmentWage.from_date.desc())
        .subquery()
    )


# --- assignments


def get(
    session: Session, actor: Actor, assignment_id: int, lock: bool = False
) -> Assignment | None:
    query = select(Assignment).where(Assignment.id == assignment_id, *visible(actor))
    return session.scalar(
        query.with_for_update().execution_options(populate_existing=True) if lock else query
    )


def search(
    session: Session,
    actor: Actor,
    people: Subquery,
    text: str,
    industry_id: int | None,
    ended: bool,
    today: date,
    offset: int,
    limit: int,
) -> Sequence[Assignment]:
    """`people` is the workers' directory: id, code, full_name."""
    query = select(Assignment).join(people, people.c.id == Assignment.worker_id)
    over = Assignment.end_date < today
    query = query.where(
        ~Assignment.cancelled, over if ended else or_(Assignment.end_date.is_(None), ~over)
    )
    query = query.where(*visible(actor))
    if industry_id is not None:
        query = query.where(Assignment.industry_id == industry_id)
    if text:
        query = query.where(
            or_(
                people.c.full_name.icontains(text, autoescape=True),
                people.c.code.istartswith(text, autoescape=True),
            )
        )
    return session.scalars(
        query.order_by(people.c.full_name, Assignment.id).offset(offset).limit(limit)
    ).all()


def of_worker(session: Session, worker_id: int) -> Sequence[Assignment]:
    """Every job that was not called off, latest first."""
    return session.scalars(
        select(Assignment)
        .where(Assignment.worker_id == worker_id, ~Assignment.cancelled)
        .order_by(Assignment.start_date.desc())
    ).all()


def of_line(session: Session, line_ids: Collection[int]) -> Sequence[Assignment]:
    return session.scalars(
        select(Assignment)
        .where(Assignment.demand_line_id.in_(line_ids), ~Assignment.cancelled)
        .order_by(Assignment.id)
    ).all()


def overlapping(
    session: Session, first: date, last: date, *conditions: ColumnElement[bool]
) -> Sequence[Assignment]:
    return session.scalars(
        select(Assignment).where(
            ~Assignment.cancelled,
            Assignment.start_date <= last,
            or_(Assignment.end_date.is_(None), Assignment.end_date >= first),
            *conditions,
        )
    ).all()


def busy(start: date, end: date | None) -> Select[tuple[int]]:
    """Workers with a job that touches this period."""
    period = func.daterange(literal(start, Date), literal(end, Date), "[]")
    return select(Assignment.worker_id).where(
        ~Assignment.cancelled,
        func.daterange(Assignment.start_date, Assignment.end_date, "[]").op("&&")(period),
    )


def busy_from(session: Session, starts: Mapping[int, date]) -> set[int]:
    """Of these workers, those with a job on or after their given date."""
    rows = session.execute(
        select(Assignment.worker_id, Assignment.end_date).where(
            Assignment.worker_id.in_(starts), ~Assignment.cancelled
        )
    )
    return {worker for worker, end in rows if end is None or end >= starts[worker]}


def wages(session: Session, assignment_ids: Collection[int]) -> dict[int, list[AssignmentWage]]:
    """Oldest first."""
    found: dict[int, list[AssignmentWage]] = {}
    for row in session.scalars(
        select(AssignmentWage)
        .where(AssignmentWage.assignment_id.in_(assignment_ids))
        .order_by(AssignmentWage.from_date)
    ):
        found.setdefault(row.assignment_id, []).append(row)
    return found


# --- legal figures


def minimum_wages(session: Session) -> Sequence[MinimumWage]:
    return session.scalars(
        select(MinimumWage).order_by(
            MinimumWage.state, MinimumWage.effective_from.desc(), MinimumWage.monthly
        )
    ).all()


def limits(session: Session) -> Sequence[StatutoryLimit]:
    return session.scalars(
        select(StatutoryLimit).order_by(StatutoryLimit.kind, StatutoryLimit.effective_from.desc())
    ).all()


def rates(session: Session) -> Sequence[ContributionRate]:
    return session.scalars(
        select(ContributionRate).order_by(
            ContributionRate.kind, ContributionRate.effective_from.desc()
        )
    ).all()


def industries_with_work(session: Session, first: date, last: date) -> dict[int, int]:
    """Industry and area ids."""
    rows = session.execute(
        select(Assignment.industry_id, Assignment.area_id)
        .distinct()
        .where(
            ~Assignment.cancelled,
            Assignment.start_date <= last,
            or_(Assignment.end_date.is_(None), Assignment.end_date >= first),
        )
    )
    return {industry: area for industry, area in rows}


def licences(session: Session) -> Sequence[Licence]:
    return session.scalars(
        select(Licence).order_by(Licence.retired, Licence.state, Licence.valid_to.desc())
    ).all()


# --- counts


def headcount(
    session: Session,
    people: Subquery,
    area_states: Mapping[int, str],
    migrant_limit: Decimal | None,
    day: date,
) -> list[tuple[int, int, int, int]]:
    """(area, industry, workers, inter-state migrants) for everyone deployed on a day."""
    if not area_states:
        return []
    pay = wages_on(day)
    away = people.c.home_state != case(dict(area_states), value=Assignment.area_id)
    migrant = and_(away, pay.c.monthly <= migrant_limit) if migrant_limit else false()
    rows = session.execute(
        select(
            Assignment.area_id,
            Assignment.industry_id,
            func.count(),
            func.count().filter(migrant),
        )
        .join(people, people.c.id == Assignment.worker_id)
        .outerjoin(pay, pay.c.assignment_id == Assignment.id)
        .where(on_day(day))
        .group_by(Assignment.area_id, Assignment.industry_id)
    )
    return [(area, industry, total, away_count) for area, industry, total, away_count in rows]


def below_minimum(
    session: Session, minimum: Mapping[tuple[int, str], Decimal], day: date, limit: int
) -> tuple[int, Sequence[Assignment]]:
    """How many are paid less today than the minimum for their (area, wage class), and the first
    of them."""
    if not minimum:
        return 0, []
    pay = wages_on(day)
    needed = case(
        *(
            (and_(Assignment.area_id == area, Assignment.wage_class == wage_class), monthly)
            for (area, wage_class), monthly in minimum.items()
        )
    )
    under = (on_day(day), pay.c.monthly < needed)
    count = session.scalar(
        select(func.count())
        .select_from(Assignment)
        .join(pay, pay.c.assignment_id == Assignment.id)
        .where(*under)
    )
    if not count:
        return 0, []
    first = select(Assignment).join(pay, pay.c.assignment_id == Assignment.id).where(*under)
    return count, session.scalars(first.order_by(Assignment.id).limit(limit)).all()


def at_work(session: Session, actor: Actor, day: date) -> dict[int, int]:
    """People deployed on a day, by industry."""
    rows = session.execute(
        select(Assignment.industry_id, func.count())
        .where(on_day(day), *visible(actor))
        .group_by(Assignment.industry_id)
    )
    return {industry_id: people for industry_id, people in rows}
