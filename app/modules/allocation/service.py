"""Who works where, at what wage. Every way to create an assignment goes through the wage check."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, NotFound
from app.core.i18n import translate
from app.core.permissions import Actor
from app.integrations.sms import SmsSender
from app.modules.allocation import repository
from app.modules.allocation.compliance import WageRules
from app.modules.allocation.models import END_REASONS, Assignment, AssignmentWage
from app.modules.auth import accounts
from app.modules.demand import service as demands
from app.modules.demand.models import FILLING, Demand, DemandLine
from app.modules.demand.schemas import DemandInput
from app.modules.industries import service as industries
from app.modules.workers import service as workers
from app.modules.workers.models import Worker

PAGE = 50
CANDIDATES = 50
AHEAD = timedelta(days=90)
# A start or a new wage may be written down a little late, but not rewrite old months.
LATE_START = timedelta(days=7)
LATE_WAGE = timedelta(days=31)


# --- reading


def get(session: Session, actor: Actor, assignment_id: int, lock: bool = False) -> Assignment:
    actor.require("hr", "area_manager", "admin")
    found = repository.get(session, actor, assignment_id, lock)
    if found is None:
        raise NotFound("assignment_not_found")
    return found


def search(
    session: Session,
    actor: Actor,
    today: date,
    text: str = "",
    industry_id: int | None = None,
    ended: bool = False,
    page: int = 1,
) -> tuple[Sequence[Assignment], bool]:
    actor.require("hr", "area_manager", "admin")
    found = repository.search(
        session,
        actor,
        workers.directory(),
        text.strip(),
        industry_id,
        ended,
        today,
        (page - 1) * PAGE,
        PAGE + 1,
    )
    return found[:PAGE], len(found) > PAGE


def wage_history(session: Session, assignment: Assignment) -> list[AssignmentWage]:
    """Call with an assignment returned by `get`, which checks access."""
    return repository.wages(session, [assignment.id])[assignment.id]


def wage_on(history: Sequence[AssignmentWage], day: date) -> Decimal:
    """The first wage counts before it starts, for a job that has not begun."""
    started = [row.monthly for row in history if row.from_date <= day]
    return started[-1] if started else history[0].monthly


def on_demand(session: Session, items: Collection[DemandLine]) -> dict[int, list[Assignment]]:
    """People by demand line, for a demand whose access has been checked."""
    found: dict[int, list[Assignment]] = {}
    for assignment in repository.of_line(session, [line.id for line in items]):
        if assignment.demand_line_id is not None:
            found.setdefault(assignment.demand_line_id, []).append(assignment)
    return found


@dataclass(frozen=True)
class OwnJob:
    industry: str
    skill: str
    start_date: date
    end_date: date | None
    monthly: Decimal


def own_jobs(session: Session, actor: Actor, today: date) -> list[OwnJob]:
    """A worker's present and next job, only ever their own."""
    if actor.role != "worker" or actor.worker_id is None:
        return []
    jobs = [
        a
        for a in reversed(repository.of_worker(session, actor.worker_id))
        if a.end_date is None or a.end_date >= today
    ]
    names = industries.names(session, {a.industry_id for a in jobs})
    wages = repository.wages(session, [a.id for a in jobs])
    return [
        OwnJob(names[a.industry_id], a.skill, a.start_date, a.end_date, wage_on(wages[a.id], today))
        for a in jobs
    ]


def works_at(session: Session, worker_id: int, today: date) -> int | None:
    """For other services, about a worker they have checked: the industry of their job today."""
    for job in repository.of_worker(session, worker_id):
        if job.start_date <= today and (job.end_date is None or job.end_date >= today):
            return job.industry_id
    return None


def current_industry(session: Session, worker_id: int, today: date) -> int | None:
    """For other services, about a worker they have checked: where they work now, else where they
    worked last, else where they will start."""
    jobs = repository.of_worker(session, worker_id)  # latest first
    started = [a for a in jobs if a.start_date <= today]
    chosen = started[0] if started else jobs[-1] if jobs else None
    return chosen.industry_id if chosen else None


def at_industry(
    session: Session, industry_id: int, first: date, last: date
) -> Sequence[Assignment]:
    """For the attendance service: jobs that touch these days, at an industry it has checked."""
    return repository.overlapping(session, first, last, Assignment.industry_id == industry_id)


def at_work(session: Session, actor: Actor, day: date) -> dict[int, int]:
    """People deployed on a day, by industry."""
    return repository.at_work(session, actor, day)


def industries_with_work(session: Session, first: date, last: date) -> dict[int, int]:
    """For payroll: industry and area ids with a job that touches these days."""
    return repository.industries_with_work(session, first, last)


def wage_histories(
    session: Session, assignment_ids: Collection[int]
) -> dict[int, list[AssignmentWage]]:
    """For payroll, oldest first."""
    return repository.wages(session, assignment_ids)


def jobs_between(session: Session, worker_id: int, first: date, last: date) -> Sequence[Assignment]:
    """For the attendance service, about a worker it has checked."""
    return repository.overlapping(session, first, last, Assignment.worker_id == worker_id)


def with_job_since(session: Session, worker_ids: Collection[int], day: date) -> set[int]:
    """For the gate service: those who have, had or will have a job on or after this day."""
    found = repository.overlapping(session, day, date.max, Assignment.worker_id.in_(worker_ids))
    return {job.worker_id for job in found}


def job_on(session: Session, actor: Actor, worker_id: int, day: date) -> Assignment | None:
    """The job of a worker on a day, if this person may see it."""
    found = repository.overlapping(
        session, day, day, Assignment.worker_id == worker_id, *repository.visible(actor)
    )
    return found[0] if found else None


# --- assigning


def first_day(demand: Demand, today: date) -> date:
    return max(demand.start_date, today)


def candidates(
    session: Session, actor: Actor, line_id: int, text: str, now: datetime
) -> tuple[Demand, DemandLine, Sequence[Worker], str | None]:
    """Free, verified workers of the area, the asked skill first; and what blocks the wage."""
    actor.require("area_manager", "admin")
    line = demands.line_of(session, line_id)
    if line is None:
        raise NotFound("demand_not_found")
    demand = demands.get(session, actor, line.demand_id)
    if demand.status not in FILLING:
        raise Conflict("demand_moved_on")
    start = first_day(demand, ist_date(now))
    people = workers.available(
        session,
        actor,
        demand.area_id,
        line.skill,
        text.strip(),
        repository.busy(start, demand.end_date),
        CANDIDATES,
    )
    problem = WageRules(session).problem(demand.area_id, line.wage_class, line.monthly_wage, start)
    return demand, line, people, problem


def assign(
    session: Session,
    actor: Actor,
    line_id: int,
    worker_ids: Collection[int],
    start: date | None,
    now: datetime,
) -> list[int]:
    """Put workers on a demand line: all of them, or none if there is any problem."""
    actor.require("area_manager", "admin")
    demand, line = demands.lock_line(session, actor, line_id)
    if demand.status not in FILLING:
        raise Conflict("demand_moved_on")
    chosen = sorted(set(worker_ids))
    if not chosen:
        raise AppError("workers_needed")
    if len(chosen) > line.quantity - line.filled:
        raise Conflict("line_full")
    today = ist_date(now)
    earliest = max(demand.start_date, today - LATE_START)
    if start is None or not earliest <= start <= max(demand.start_date, today) + AHEAD:
        raise AppError("start_invalid")
    if demand.end_date is not None and start > demand.end_date:
        raise AppError("start_invalid")
    for worker_id in chosen:
        worker = workers.get(session, actor, worker_id)
        if worker.status != "VERIFIED":
            raise Conflict("worker_not_verified")
        if worker.area_id != demand.area_id:
            raise Conflict("worker_other_area")
    row = WageRules(session).check(demand.area_id, line.wage_class, line.monthly_wage, start)
    made = [
        Assignment(
            area_id=demand.area_id,
            industry_id=demand.industry_id,
            worker_id=worker_id,
            demand_line_id=line.id,
            skill=line.skill,
            wage_class=line.wage_class,
            start_date=start,
            end_date=demand.end_date,
            created_by=actor.user_id,
            created_at=now,
        )
        for worker_id in chosen
    ]
    session.add_all(made)
    try:
        session.flush()
        session.add_all(
            AssignmentWage(
                assignment_id=a.id,
                from_date=start,
                monthly=line.monthly_wage,
                minimum_wage_id=row.id,
            )
            for a in made
        )
        demands.fill(session, demand, line, len(made))
        if demand.replaces_assignment_id is not None:
            _hand_over(session, demand.replaces_assignment_id, start)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("worker_taken") from exc
    return [a.id for a in made]


def _hand_over(session: Session, assignment_id: int, start: date) -> None:
    """The person being replaced works until the day before, unless they stop earlier."""
    old = session.get(Assignment, assignment_id, with_for_update=True, populate_existing=True)
    if old is None or old.cancelled:
        return
    last = max(old.start_date, start - timedelta(days=1))
    if old.end_date is None or old.end_date > last:
        old.end_date, old.end_reason = last, "REPLACED"


def ask_replacement(
    session: Session, actor: Actor, assignment_id: int, data: DemandInput, now: datetime
) -> Demand:
    """The person stays at work until someone else is assigned."""
    old = get(session, actor, assignment_id)
    if old.cancelled:
        raise Conflict("assignment_over")
    line = data.line.model_copy(update={"skill": old.skill, "quantity": 1})
    data = data.model_copy(update={"line": line})
    original = demands.line_of(session, old.demand_line_id)
    return demands.create_replacement(
        session, actor, old.id, original, old.industry_id, old.wage_class, data, now
    )


# --- changing


def end(
    session: Session,
    actor: Actor,
    assignment_id: int,
    last_day: date | None,
    reason: str,
    now: datetime,
) -> None:
    """Set the last day. A last day before the start means that the job never began."""
    actor.require("area_manager", "admin")
    found = get(session, actor, assignment_id, lock=True)
    today = ist_date(now)
    if found.cancelled or (found.end_date is not None and found.end_date < today):
        raise Conflict("assignment_over")
    if last_day is None or last_day > today + AHEAD:
        raise AppError("end_invalid")
    if found.end_date is not None and last_day > found.end_date:
        raise AppError("end_invalid")
    if reason not in END_REASONS or reason == "REPLACED":
        raise AppError("reason_missing")
    found.end_reason = reason
    if last_day < found.start_date:
        found.cancelled = True
        if found.demand_line_id is not None:
            demands.unfill(session, found.demand_line_id)
    else:
        found.end_date = last_day
    session.commit()


def raise_wage(
    session: Session,
    actor: Actor,
    assignment_id: int,
    monthly: Decimal | None,
    from_date: date | None,
    now: datetime,
) -> None:
    """A higher wage from a date. The earlier wage stays on record for the days before it."""
    actor.require("area_manager", "admin")
    found = get(session, actor, assignment_id, lock=True)
    today = ist_date(now)
    if found.cancelled or (found.end_date is not None and found.end_date < today):
        raise Conflict("assignment_over")
    latest = wage_history(session, found)[-1]
    if monthly is None or monthly <= latest.monthly:
        raise AppError("wage_not_higher")
    if from_date is None or not today - LATE_WAGE <= from_date <= today + AHEAD:
        raise AppError("date_needed")
    if from_date <= latest.from_date or (found.end_date and from_date > found.end_date):
        raise AppError("date_needed")
    row = WageRules(session).check(found.area_id, found.wage_class, monthly, from_date)
    session.add(
        AssignmentWage(
            assignment_id=found.id, from_date=from_date, monthly=monthly, minimum_wage_id=row.id
        )
    )
    session.commit()


def raise_to_minimum(session: Session, actor: Actor, now: datetime) -> int:
    """Lift everyone who is below today's minimum wage up to it, from the day the minimum started.
    Months that are already paid are settled by the next wage run."""
    actor.require("admin")
    today = ist_date(now)
    rules = WageRules(session)
    _, people = repository.below_minimum(session, rules.minimums_on(today), today, 200_000)
    histories = repository.wages(session, [a.id for a in people])
    for found in people:
        latest = histories[found.id][-1]
        needed = rules.minimum(found.area_id, found.wage_class, today)
        if needed is None or needed.monthly <= latest.monthly:
            continue  # a raise is already planned
        rules.check(found.area_id, found.wage_class, needed.monthly, today)
        start = max(needed.effective_from, found.start_date)
        if start <= latest.from_date:
            start = max(today, latest.from_date + timedelta(days=1))
        session.add(
            AssignmentWage(
                assignment_id=found.id,
                from_date=start,
                monthly=needed.monthly,
                minimum_wage_id=needed.id,
            )
        )
    session.commit()
    return len(people)


def notify(session: Session, assignment_id: int, sms: SmsSender) -> None:
    """Tell the worker that there is a job to look at. The message holds no details."""
    found = session.get(Assignment, assignment_id)
    if found is None or found.cancelled:
        return
    text = " ".join(translate(lang, "sms.NEW_JOB") for lang in ("hi", "en"))
    for phone in accounts.worker_phones(session, [found.worker_id]).values():
        sms.send(phone, text)


# --- import of people who are already at work


@dataclass(frozen=True)
class ImportedAssignment:
    worker_id: int
    industry_id: int
    area_id: int
    skill: str
    wage_class: str
    monthly: Decimal
    start_date: date


def busy_from(session: Session, starts: Mapping[int, date]) -> set[int]:
    return repository.busy_from(session, starts)


def import_problem(rules: WageRules, item: ImportedAssignment, today: date) -> str | None:
    """The file gives the wage paid now, so it is compared with the minimum of today, or of the
    first day for a job that has not begun."""
    day = max(item.start_date, today)
    return rules.problem(item.area_id, item.wage_class, item.monthly, day)


def add_imported(
    session: Session, items: Sequence[ImportedAssignment], created_by: int | None, now: datetime
) -> list[int]:
    """The caller commits."""
    rules, today = WageRules(session), ist_date(now)
    rows = [
        rules.check(i.area_id, i.wage_class, i.monthly, max(i.start_date, today)) for i in items
    ]
    made = [
        Assignment(
            area_id=i.area_id,
            industry_id=i.industry_id,
            worker_id=i.worker_id,
            skill=i.skill,
            wage_class=i.wage_class,
            start_date=i.start_date,
            created_by=created_by,
            created_at=now,
        )
        for i in items
    ]
    session.add_all(made)
    session.flush()
    session.add_all(
        AssignmentWage(
            assignment_id=a.id, from_date=i.start_date, monthly=i.monthly, minimum_wage_id=row.id
        )
        for a, i, row in zip(made, items, rows, strict=True)
    )
    session.flush()
    return [a.id for a in made]
