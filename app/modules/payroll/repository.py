from collections.abc import Collection, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, delete, false, func, insert, select
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.auth.models import Area
from app.modules.payroll.models import Adjustment, Deduction, Payslip, WageRun, WagesSent
from app.modules.workers.models import Worker

AMOUNTS = (
    "basic", "overtime_pay", "arrears", "gross", "epf", "esic", "recovered", "other", "net",
    "employer_epf", "employer_esic",
)  # fmt: skip


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Runs are for payroll and admins. Workers reach their own payslips through `own`."""
    return [] if actor.role in ("payroll", "admin") else [false()]


def run(session: Session, actor: Actor, run_id: int) -> WageRun | None:
    return session.scalar(select(WageRun).where(WageRun.id == run_id, *visible(actor)))


def lock(session: Session, run_id: int) -> WageRun | None:
    """Locks every run of the industry, so that two of its months cannot settle the same
    adjustment at the same moment."""
    industry = select(WageRun.industry_id).where(WageRun.id == run_id).scalar_subquery()
    rows = session.scalars(
        select(WageRun)
        .where(WageRun.industry_id == industry)
        .order_by(WageRun.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    return next((row for row in rows if row.id == run_id), None)


def start(session: Session, rows: Sequence[Mapping[str, Any]]) -> None:
    if rows:
        session.execute(
            upsert(WageRun)
            .values(list(rows))
            .on_conflict_do_nothing(index_elements=["industry_id", "month"])
        )


def of_month(session: Session, actor: Actor, month: date) -> Sequence[WageRun]:
    return session.scalars(select(WageRun).where(WageRun.month == month, *visible(actor))).all()


def count_status(session: Session, actor: Actor, status: str) -> int:
    query = select(func.count(WageRun.id)).where(WageRun.status == status, *visible(actor))
    return session.scalar(query) or 0


def totals(session: Session, run_ids: Collection[int]) -> dict[int, dict[str, Decimal]]:
    """People and every amount, by run."""
    sums = [func.sum(getattr(Payslip, name)).label(name) for name in AMOUNTS]
    rows = session.execute(
        select(Payslip.run_id, func.count().label("people"), *sums)
        .where(Payslip.run_id.in_(run_ids))
        .group_by(Payslip.run_id)
    ).mappings()
    return {row["run_id"]: dict(row) for row in rows}


def progress(session: Session, actor: Actor, month: date, area_id: int | None) -> dict[str, int]:
    """Runs of a month by status."""
    query = select(WageRun.status, func.count()).where(WageRun.month == month, *visible(actor))
    if area_id is not None:
        query = query.where(WageRun.area_id == area_id)
    return {status: runs for status, runs in session.execute(query.group_by(WageRun.status))}


def by_month(
    session: Session, actor: Actor, since: date, area_id: int | None
) -> dict[date, tuple[int, Decimal, Decimal]]:
    """People paid, wages before deductions and wages paid out, of locked runs."""
    query = (
        select(
            WageRun.month,
            func.count().filter(Payslip.net > 0),
            func.sum(Payslip.gross),
            func.sum(Payslip.net),
        )
        .join(Payslip, Payslip.run_id == WageRun.id)
        .where(WageRun.status == "APPROVED", WageRun.month >= since, *visible(actor))
        .group_by(WageRun.month)
    )
    if area_id is not None:
        query = query.where(WageRun.area_id == area_id)
    return {month: (people, gross, net) for month, people, gross, net in session.execute(query)}


def locked_before(
    session: Session, industry_id: int, month: date, since: date
) -> dict[date, WageRun]:
    rows = session.scalars(
        select(WageRun).where(
            WageRun.industry_id == industry_id,
            WageRun.status == "APPROVED",
            WageRun.month < month,
            WageRun.month >= since,
        )
    )
    return {row.month: row for row in rows}


def settled(
    session: Session, industry_id: int, months: Mapping[date, WageRun]
) -> dict[tuple[date, int], tuple[Decimal, Decimal]]:
    """Basic and overtime already paid for locked months, with adjustments from locked runs."""
    found: dict[tuple[date, int], tuple[Decimal, Decimal]] = {}
    if not months:
        return found
    month_of = {row.id: month for month, row in months.items()}
    for run_id, worker, basic, overtime in session.execute(
        select(Payslip.run_id, Payslip.worker_id, Payslip.basic, Payslip.overtime_pay).where(
            Payslip.run_id.in_(month_of)
        )
    ):
        found[month_of[run_id], worker] = (basic, overtime)
    for month, worker, basic, overtime in session.execute(
        select(
            Adjustment.month,
            Adjustment.worker_id,
            func.sum(Adjustment.basic),
            func.sum(Adjustment.overtime),
        )
        .join(WageRun, WageRun.id == Adjustment.run_id)
        .where(
            WageRun.industry_id == industry_id,
            WageRun.status == "APPROVED",
            Adjustment.month.in_(months),
        )
        .group_by(Adjustment.month, Adjustment.worker_id)
    ):
        had = found.get((month, worker), (Decimal(0), Decimal(0)))
        found[month, worker] = (had[0] + basic, had[1] + overtime)
    return found


def replace(
    session: Session,
    run_id: int,
    payslips: Sequence[Mapping[str, Any]],
    adjustments: Sequence[Mapping[str, Any]],
) -> None:
    session.execute(delete(Adjustment).where(Adjustment.run_id == run_id))
    session.execute(delete(Payslip).where(Payslip.run_id == run_id))
    if payslips:
        session.execute(insert(Payslip), list(payslips))
    if adjustments:
        session.execute(insert(Adjustment), list(adjustments))


def stored(session: Session, run_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """As plain rows, in the same order and shape as a calculation."""
    slips = session.execute(
        select(*Payslip.__table__.columns)
        .where(Payslip.run_id == run_id)
        .order_by(Payslip.worker_id)
    ).mappings()
    changes = session.execute(
        select(*Adjustment.__table__.columns)
        .where(Adjustment.run_id == run_id)
        .order_by(Adjustment.worker_id, Adjustment.month)
    ).mappings()
    return [dict(row) for row in slips], [dict(row) for row in changes]


def payslips(session: Session, run_id: int) -> Sequence[Payslip]:
    return session.scalars(
        select(Payslip).where(Payslip.run_id == run_id).order_by(Payslip.worker_id)
    ).all()


def payslip(session: Session, run_id: int, worker_id: int) -> Payslip | None:
    return session.get(Payslip, (run_id, worker_id))


def adjustments(session: Session, run_id: int, worker_id: int) -> Sequence[Adjustment]:
    return session.scalars(
        select(Adjustment)
        .where(Adjustment.run_id == run_id, Adjustment.worker_id == worker_id)
        .order_by(Adjustment.month)
    ).all()


def deductions(session: Session, run_id: int, worker_id: int | None = None) -> Sequence[Deduction]:
    query = select(Deduction).where(Deduction.run_id == run_id).order_by(Deduction.id)
    if worker_id is not None:
        query = query.where(Deduction.worker_id == worker_id)
    return session.scalars(query).all()


def own(
    session: Session, worker_id: int, run_id: int | None = None
) -> list[tuple[Payslip, WageRun]]:
    """A worker's locked payslips, latest first."""
    query = (
        select(Payslip, WageRun)
        .join(WageRun, WageRun.id == Payslip.run_id)
        .where(Payslip.worker_id == worker_id, WageRun.status == "APPROVED")
        .order_by(WageRun.month.desc(), WageRun.id)
        .limit(36)
    )
    if run_id is not None:
        query = query.where(WageRun.id == run_id)
    return list(session.execute(query).tuples())


def costs(
    session: Session, run_ids: Collection[int]
) -> dict[int, tuple[int, Decimal, Decimal, Decimal]]:
    rows = session.execute(
        select(
            Payslip.run_id,
            func.count().filter(Payslip.paid_days > 0),
            func.sum(Payslip.gross - Payslip.recovered),
            func.sum(Payslip.employer_epf),
            func.sum(Payslip.employer_esic),
        )
        .where(Payslip.run_id.in_(run_ids))
        .group_by(Payslip.run_id)
    ).tuples()
    return {run_id: (people, wages, epf, esic) for run_id, people, wages, epf, esic in rows}


def long_serving(
    session: Session,
    actor: Actor,
    since: date,
    days: int,
    wage_limit: Decimal,
    limit: int,
    offset: int,
) -> list[tuple[int, int]]:
    worked = func.sum(Payslip.present + Payslip.half_days)
    query = (
        select(Payslip.worker_id, worked)
        .join(WageRun, WageRun.id == Payslip.run_id)
        .join(Worker, Worker.id == Payslip.worker_id)
        .join(Area, Area.id == Worker.area_id)
        .where(
            WageRun.status == "APPROVED",
            WageRun.month >= since,
            Worker.home_state != Area.state,
        )
        .group_by(Payslip.worker_id)
        .having(worked >= days, func.max(Payslip.monthly) <= wage_limit)
        .order_by(worked.desc(), Payslip.worker_id)
        .limit(limit)
        .offset(offset)
    )
    if actor.role == "area_manager":
        query = query.where(Worker.area_id.in_(actor.area_ids))
    elif actor.role != "admin":
        query = query.where(false())
    return [(worker_id, int(total)) for worker_id, total in session.execute(query)]


def sent_on(session: Session, run_ids: Collection[int]) -> dict[int, date]:
    query = select(WagesSent.run_id, WagesSent.sent_on).where(WagesSent.run_id.in_(run_ids))
    return {run_id: day for run_id, day in session.execute(query)}
