"""Monthly wage runs: calculate, submit, a second person approves, locked.

One run per industry and month. A day of attendance belongs to one industry, so it can only be paid
once. A locked run is never edited: when attendance or a wage of a locked month changes later, the
industry's next run pays or takes back the difference by itself.
"""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Any

from sqlalchemy.orm import Session

from app.core.audit import record
from app.core.clock import ist_date
from app.core.config import get_settings
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.core.redact import remove_long_numbers
from app.core.table import safe, to_csv
from app.modules.allocation import service as allocation
from app.modules.allocation.compliance import WageRules, limits_on, rates_on
from app.modules.allocation.models import RATE_KINDS, Assignment, AssignmentWage
from app.modules.attendance import register
from app.modules.industries import service as industries
from app.modules.payroll import bank, repository
from app.modules.payroll.calculation import (
    ZERO,
    Change,
    Earned,
    Entry,
    Rates,
    earn,
    last_day,
    month_days,
    pay,
)
from app.modules.payroll.models import (
    DEDUCTION_KINDS,
    Adjustment,
    Deduction,
    Payslip,
    WageRun,
    WagesSent,
)
from app.modules.workers import service as workers
from app.modules.workers.models import Worker

LOOK_BACK = timedelta(days=366)  # how far back a change in a locked month is still settled
SHOWN_PROBLEMS = 200
BATCH_SECONDS = 20
PAGE = 50


def first_of(day: date) -> date:
    return day.replace(day=1)


def last_month(today: date) -> date:
    return first_of(first_of(today) - timedelta(days=1))


# --- the calculation


@dataclass
class Result:
    payslips: list[dict[str, Any]] = field(default_factory=list)
    adjustments: list[dict[str, Any]] = field(default_factory=list)
    problems: list[dict[str, Any]] = field(default_factory=list)

    def problem(
        self, code: str, count: int = 1, worker_id: int | None = None, blocks: bool = True
    ) -> None:
        self.problems.append(
            {"code": code, "count": count, "worker_id": worker_id, "blocks": blocks}
        )


def _esic_period(month: date) -> date:
    """Contribution periods start in April and October; cover lasts until the period ends."""
    if month.month >= 10:
        return date(month.year, 10, 1)
    return date(month.year, 4, 1) if month.month >= 4 else date(month.year - 1, 10, 1)


def _lowest(history: Sequence[AssignmentWage], since: date, until: date) -> Decimal:
    """The lowest wage in force between two days. Wages only rise."""
    return allocation.wage_on(history, min(max(since, history[0].from_date), until))


def compute(session: Session, run: WageRun) -> Result:
    """Everything in a run, from approved attendance and wage history. Writes nothing."""
    result = Result()
    month, end = run.month, last_day(run.month)
    locked = repository.locked_before(session, run.industry_id, month, month - LOOK_BACK)
    since = min([month, *locked])

    jobs: dict[int, list[Assignment]] = defaultdict(list)
    for job in allocation.at_industry(session, run.industry_id, since, end):
        jobs[job.worker_id].append(job)
    days = register.days_of(session, run.industry_id, since, end)
    histories = allocation.wage_histories(
        session, {j.id for found in jobs.values() for j in found} | {d.assignment_id for d in days}
    )
    rules = WageRules(session)
    job_of = {j.id: j for found in jobs.values() for j in found}

    def wage(assignment_id: int, day: date) -> Decimal:
        agreed = allocation.wage_on(histories[assignment_id], day)
        job = job_of.get(assignment_id)
        return rules.at_least(job.area_id, job.wage_class, agreed, day) if job else agreed

    entries: dict[tuple[date, int], list[Entry]] = defaultdict(list)
    entered: dict[int, set[date]] = defaultdict(set)
    last_job: dict[int, int] = {}
    for d in days:
        key = first_of(d.work_date)
        if key == month:
            entered[d.worker_id].add(d.work_date)
        if d.approved:
            entries[key, d.worker_id].append(
                Entry(d.work_date, d.status, d.overtime, wage(d.assignment_id, d.work_date))
            )
            last_job[d.worker_id] = d.assignment_id  # the rows come by date
    for worker_id, found in jobs.items():
        last_job[worker_id] = max(found, key=lambda j: j.start_date).id

    def works(worker_id: int, day: date) -> bool:
        return any(
            j.start_date <= day and (j.end_date is None or day <= j.end_date)
            for j in jobs.get(worker_id, ())
        )

    def earned(on: date, worker_id: int) -> Earned:
        return earn(on, entries.get((on, worker_id), []), lambda day: works(worker_id, day))

    owed: dict[int, list[Change]] = defaultdict(list)
    paid = repository.settled(session, run.industry_id, locked)
    for past, worker_id in sorted(paid.keys() | {key for key in entries if key[0] in locked}):
        due, had = earned(past, worker_id), paid.get((past, worker_id), (ZERO, ZERO))
        if (due.basic, due.overtime) != had:
            change = Change(past, due.basic - had[0], due.overtime - had[1])
            owed[worker_id].append(change)

    other: dict[int, Decimal] = defaultdict(Decimal)
    for item in repository.deductions(session, run.id):
        other[item.worker_id] += item.amount

    limits, rates = limits_on(session, end), rates_on(session, end)
    if any(kind not in rates for kind in RATE_KINDS) or not {"EPF", "ESIC"} <= limits.keys():
        raise Conflict("rate_missing")
    checked = [rates[kind].verified_at for kind in RATE_KINDS]
    checked += [limits[kind].verified_at for kind in ("EPF", "ESIC")]
    if get_settings().app_env == "production" and None in checked:
        result.problem("RATE_UNVERIFIED")
    figures = Rates({kind: row.percent for kind, row in rates.items()}, limits["EPF"].monthly)

    if waiting := register.unapproved(session, run.industry_id, month, end):
        result.problem("SHEETS_WAITING", waiting)
    if disputes := register.open_disputes(session, run.industry_id, month, end):
        result.problem("DISPUTES_OPEN", disputes, blocks=False)

    calendar = month_days(month)
    working = {w for w in jobs if any(works(w, day) for day in calendar)}
    here = working | {w for on, w in entries if on == month}
    for worker_id in sorted(here | owed.keys() | other.keys()):
        history = histories[last_job[worker_id]]
        missing = [d for d in calendar if works(worker_id, d) and d not in entered[worker_id]]
        if missing:
            result.problem("DAYS_MISSING", len(missing), worker_id)
        for job in jobs.get(worker_id, ()):
            employed = [
                d
                for d in calendar
                if job.start_date <= d and (job.end_date is None or d <= job.end_date)
            ]
            found_problems = {
                rules.problem(
                    job.area_id, job.wage_class, allocation.wage_on(histories[job.id], d), d
                )
                for d in employed
            }
            if found_problems & {"wage_row_missing", "wage_unverified"}:
                result.problem("NO_MINIMUM", 1, worker_id)
                break
            if "wage_below_minimum" in found_problems:
                result.problem("BELOW_MINIMUM", 1, worker_id, blocks=False)
                break
        work = earned(month, worker_id)
        slip = pay(
            work,
            owed.get(worker_id, []),
            other.get(worker_id, ZERO),
            figures,
            has_epf=_lowest(history, date.min, end) <= limits["EPF"].monthly,
            has_esic=_lowest(history, _esic_period(month), end) <= limits["ESIC"].monthly,
        )
        if slip.other != other.get(worker_id, ZERO):
            result.problem("DEDUCTION_TOO_HIGH", 1, worker_id)
        amounts = asdict(slip)
        amounts.pop("changes")
        result.payslips.append(
            {
                "run_id": run.id,
                "worker_id": worker_id,
                "area_id": run.area_id,
                "monthly": wage(last_job[worker_id], end),
                "present": work.marks["PRESENT"],
                "half_days": work.marks["HALF_DAY"],
                "paid_leave": work.marks["PAID_LEAVE"],
                "holidays": work.marks["HOLIDAY"],
                "weekly_offs": work.marks["WEEKLY_OFF"],
                "absent": work.marks["ABSENT"],
                "paid_days": work.paid_days,
                "overtime_hours": work.hours,
                **amounts,
            }
        )
        result.adjustments += [
            {
                "run_id": run.id,
                "worker_id": worker_id,
                "month": change.month,
                "basic": change.basic,
                "overtime": change.overtime,
            }
            for change in slip.changes
        ]
    return result


def _calculate(session: Session, run: WageRun, now: datetime) -> None:
    """The run is locked and a draft. The caller commits."""
    result = compute(session, run)
    repository.replace(session, run.id, result.payslips, result.adjustments)
    run.blocked = any(p["blocks"] for p in result.problems)
    # Whatever stops the run comes first, in case the list is cut.
    result.problems.sort(key=lambda p: not p["blocks"])
    run.problems = result.problems[:SHOWN_PROBLEMS]
    run.version += 1
    run.calculated_at = now


# --- the steps


def _check_month(month: date, now: datetime) -> None:
    if month.day != 1 or last_day(month) >= ist_date(now):
        raise AppError("month_not_over")


def start_all(session: Session, actor: Actor, month: date, now: datetime) -> list[int]:
    """Open a draft for every industry with workers that month. Returns the drafts, which jobs then
    calculate one by one."""
    actor.require("payroll", "admin")
    _check_month(month, now)
    found = allocation.industries_with_work(session, month, last_day(month))
    settled = repository.of_month(session, actor, last_month(month))
    # An industry whose last workers left may still have something to settle.
    found |= {run.industry_id: run.area_id for run in settled}
    repository.start(
        session,
        [
            {
                "area_id": area_id,
                "industry_id": industry_id,
                "month": month,
                "status": "DRAFT",
                "version": 0,
                "problems": [],
                "blocked": True,
                "created_by": actor.user_id,
            }
            for industry_id, area_id in sorted(found.items())
        ],
    )
    session.commit()
    return [r.id for r in repository.of_month(session, actor, month) if r.status == "DRAFT"]


def calculate_job(session: Session, run_id: int, now: datetime) -> None:
    """Job: safe to repeat."""
    run = repository.lock(session, run_id)
    if run is None or run.status != "DRAFT":
        return
    _calculate(session, run, now)
    session.commit()


def _lock(session: Session, actor: Actor, run_id: int, status: str) -> WageRun:
    actor.require("payroll", "admin")
    run = repository.lock(session, run_id)
    if run is None:
        raise NotFound("run_not_found")
    if run.status != status:
        raise Conflict("run_moved_on")
    return run


def calculate(session: Session, actor: Actor, run_id: int, now: datetime) -> None:
    run = _lock(session, actor, run_id, "DRAFT")
    _calculate(session, run, now)
    session.commit()


def submit(session: Session, actor: Actor, run_id: int, version: int, now: datetime) -> None:
    """Send for approval. The figures must still be the ones that were on the screen."""
    run = _lock(session, actor, run_id, "DRAFT")
    if run.version != version or run.calculated_at is None:
        raise Conflict("run_changed")
    if not _same(session, run):
        _calculate(session, run, now)
        session.commit()
        raise Conflict("run_changed")
    if run.blocked:
        raise Conflict("run_blocked")
    run.status, run.note = "SUBMITTED", None
    run.submitted_by, run.submitted_at = actor.user_id, now
    session.commit()


def _same(session: Session, run: WageRun) -> bool:
    """Whether a fresh calculation gives what is stored, to the paisa."""
    fresh = compute(session, run)
    blocked = any(p["blocks"] for p in fresh.problems)
    return blocked == run.blocked and (fresh.payslips, fresh.adjustments) == repository.stored(
        session, run.id
    )


def approve(session: Session, actor: Actor, run_id: int, version: int, now: datetime) -> None:
    """A second person approves, which locks the run."""
    run = _lock(session, actor, run_id, "SUBMITTED")
    if run.version != version:
        raise Conflict("run_changed")
    if run.submitted_by == actor.user_id:
        raise Conflict("own_run")
    if not _same(session, run):
        raise Conflict("run_outdated")
    run.status, run.approved_by, run.approved_at = "APPROVED", actor.user_id, now
    session.commit()


def send_back(session: Session, actor: Actor, run_id: int, reason: str) -> None:
    run = _lock(session, actor, run_id, "SUBMITTED")
    reason = remove_long_numbers(" ".join(reason.split()))[:300]
    if not reason:
        raise AppError("reason_missing")
    run.status, run.note, run.submitted_by, run.submitted_at = "DRAFT", reason, None, None
    session.commit()


def many(
    session: Session, actor: Actor, action: str, chosen: Mapping[int, int], now: datetime
) -> tuple[int, str | None]:
    """Submit or approve several runs, each on its own. Returns how many worked and the first
    problem among the others."""
    actor.require("payroll", "admin")
    if not chosen:
        raise AppError("sheets_needed")
    step = {"submit": submit, "approve": approve}.get(action)
    if step is None:
        raise AppError("request_failed")
    done, first, started = 0, None, monotonic()
    for run_id, version in sorted(chosen.items()):
        if monotonic() - started > BATCH_SECONDS:  # a page must answer in time
            return done, first or "more_left"
        try:
            step(session, actor, run_id, version, now)
            done += 1
        except AppError as exc:
            session.rollback()
            first = first or exc.code
    return done, first


# --- deductions


def add_deduction(
    session: Session,
    actor: Actor,
    run_id: int,
    worker_id: int,
    kind: str,
    amount: Decimal | None,
    note: str,
    now: datetime,
) -> None:
    """Set one kind of deduction for a worker in a draft, and calculate again."""
    run = _lock(session, actor, run_id, "DRAFT")
    if repository.payslip(session, run.id, worker_id) is None:
        raise NotFound("run_not_found")
    note = remove_long_numbers(" ".join(note.split()))[:300]
    if kind not in DEDUCTION_KINDS:
        raise AppError("deduction_kind")
    if amount is None:
        raise AppError("amount_invalid")
    if not note:
        raise AppError("reason_missing")
    old = next(
        (d for d in repository.deductions(session, run.id, worker_id) if d.kind == kind), None
    )
    if old is None:
        old = Deduction(run_id=run.id, worker_id=worker_id, kind=kind)
        session.add(old)
    old.amount, old.note, old.created_by = amount, note, actor.user_id
    session.flush()
    _calculate(session, run, now)
    session.commit()


def remove_deduction(
    session: Session, actor: Actor, run_id: int, worker_id: int, kind: str, now: datetime
) -> None:
    run = _lock(session, actor, run_id, "DRAFT")
    for item in repository.deductions(session, run.id, worker_id):
        if item.kind == kind:
            session.delete(item)
    session.flush()
    _calculate(session, run, now)
    session.commit()


# --- reading


def get(session: Session, actor: Actor, run_id: int) -> WageRun:
    actor.require("payroll", "admin")
    run = repository.run(session, actor, run_id)
    if run is None:
        raise NotFound("run_not_found")
    return run


def of_month(
    session: Session, actor: Actor, month: date
) -> tuple[list[WageRun], dict[int, dict[str, Decimal]], dict[int, str]]:
    """Runs by industry name, their totals, and the names."""
    actor.require("payroll", "admin")
    names = industries.names(session)
    runs = sorted(repository.of_month(session, actor, month), key=lambda r: names[r.industry_id])
    return runs, repository.totals(session, [r.id for r in runs]), names


def count_waiting(session: Session, actor: Actor) -> int:
    return repository.count_status(session, actor, "SUBMITTED")


def progress(session: Session, actor: Actor, month: date, area_id: int | None) -> dict[str, int]:
    """Runs of a month by status, in one area or in all."""
    actor.require("payroll", "admin")
    return repository.progress(session, actor, month, area_id)


def by_month(
    session: Session, actor: Actor, since: date, area_id: int | None
) -> dict[date, tuple[int, Decimal, Decimal]]:
    """People paid, wages before deductions and wages paid out, of locked runs."""
    actor.require("payroll", "admin")
    return repository.by_month(session, actor, since, area_id)


def totals(session: Session, run: WageRun) -> dict[str, Decimal]:
    return repository.totals(session, [run.id]).get(run.id, {})


def people(session: Session, run: WageRun) -> list[tuple[Worker, Payslip]]:
    """Payslips by name. For a run from `get`."""
    slips = repository.payslips(session, run.id)
    who = workers.get_many(session, [s.worker_id for s in slips])
    return sorted(((who[s.worker_id], s) for s in slips), key=lambda p: (p[0].full_name, p[0].code))


@dataclass(frozen=True)
class Slip:
    run: WageRun
    payslip: Payslip
    worker: Worker
    industry: str
    adjustments: Sequence[Adjustment]
    deductions: Sequence[Deduction]


def _slip(session: Session, run: WageRun, payslip: Payslip) -> Slip:
    return Slip(
        run,
        payslip,
        workers.get_many(session, [payslip.worker_id])[payslip.worker_id],
        industries.names(session)[run.industry_id],
        repository.adjustments(session, run.id, payslip.worker_id),
        repository.deductions(session, run.id, payslip.worker_id),
    )


def slip(session: Session, actor: Actor, run_id: int, worker_id: int) -> Slip:
    run = get(session, actor, run_id)
    found = repository.payslip(session, run.id, worker_id)
    if found is None:
        raise NotFound("run_not_found")
    return _slip(session, run, found)


def own_slips(session: Session, actor: Actor) -> list[tuple[Payslip, WageRun]]:
    actor.require("worker")
    return repository.own(session, actor.worker_id) if actor.worker_id else []


def own_slip(session: Session, actor: Actor, run_id: int) -> Slip:
    actor.require("worker")
    found = repository.own(session, actor.worker_id or 0, run_id)
    if not found:
        raise NotFound("payslip_not_found")
    payslip, run = found[0]
    return _slip(session, run, payslip)


# --- for invoices


def costs(
    session: Session, run_ids: Collection[int]
) -> dict[int, tuple[int, Decimal, Decimal, Decimal]]:
    """By run: people with a paid day, wages, and the employer's EPF and ESIC. Wages taken back for
    an earlier month lower the bill, because the industry has paid for them already."""
    return repository.costs(session, run_ids)


def billed_people(session: Session, run_id: int) -> list[tuple[Worker, Payslip]]:
    """For billing, which has checked who may see the invoice of this locked run."""
    slips = repository.payslips(session, run_id)
    who = workers.get_many(session, [s.worker_id for s in slips])
    return sorted(((who[s.worker_id], s) for s in slips), key=lambda p: (p[0].full_name, p[0].code))


# --- the yearly journey allowance


def long_serving(
    session: Session, actor: Actor, today: date, page: int
) -> tuple[list[tuple[Worker, int]], bool]:
    """People from another state who worked 180 days or more, by the locked wages of the last 12
    months. Highest first."""
    actor.require("area_manager", "admin")
    since = (last_month(today) - timedelta(days=330)).replace(day=1)
    limit = limits_on(session, today).get("MIGRANT")
    if limit is None:
        return [], False
    rows = repository.long_serving(
        session, actor, since, register.JOURNEY_DAYS, limit.monthly, PAGE + 1, (page - 1) * PAGE
    )
    who = workers.get_many(session, [worker_id for worker_id, _ in rows])
    return [(who[worker_id], days) for worker_id, days in rows[:PAGE]], len(rows) > PAGE


# --- files


REGISTER = (
    "monthly", "present", "half_days", "paid_leave", "holidays", "weekly_offs", "absent",
    "paid_days", "overtime_hours", *repository.AMOUNTS,
)  # fmt: skip


def wage_register(session: Session, actor: Actor, run_id: int) -> bytes:
    """Every figure of a run, for checking and for the parallel run against the old payroll."""
    run = get(session, actor, run_id)
    lines = [["worker_code", "name", *REGISTER]]
    for worker, found in people(session, run):
        values = [str(getattr(found, name)) for name in REGISTER]
        lines.append([safe(worker.code), safe(worker.full_name), *values])
    record(session, "export", "wage_register", run.id, area_id=run.area_id)
    session.commit()
    return to_csv(lines)


def without_bank(session: Session, slips: Collection[Payslip]) -> set[int]:
    due = {s.worker_id for s in slips if s.net > 0}
    return due - bank.checked(session, due).keys()


def bank_file(session: Session, actor: Actor, run_id: int) -> bytes:
    """Payments for the bank, from a locked run. The app itself never moves money. The reference is
    the same in every copy, so that a file sent twice can be noticed."""
    run = get(session, actor, run_id)
    if run.status != "APPROVED":
        raise Conflict("run_not_approved")
    found = people(session, run)
    accounts = bank.checked(session, [w.id for w, _ in found])
    lines = [["beneficiary_name", "account_number", "ifsc", "amount", "reference"]]
    for worker, payslip in found:
        account = accounts.get(worker.id)
        if account is None or payslip.net <= 0:
            continue
        reference = f"SS{run.id}W{worker.id}"
        lines.append(
            [
                safe(account.holder_name),
                account.account_number,
                account.ifsc,
                str(payslip.net),
                reference,
            ]
        )
    record(
        session, "export", "bank_file", run.id, area_id=run.area_id,
        changes={"payments": len(lines) - 1},
    )  # fmt: skip
    session.commit()
    return to_csv(lines)


# --- wages that went to the bank


def sent_on(session: Session, run_ids: Collection[int]) -> dict[int, date]:
    """For runs the caller may see."""
    return repository.sent_on(session, run_ids)


def mark_sent(session: Session, actor: Actor, run_id: int, day: date | None, now: datetime) -> None:
    """Workers then see the day. Marking again corrects it."""
    run = _lock(session, actor, run_id, "APPROVED")
    if run.approved_at is None or day is None or day > ist_date(now):
        raise AppError("sent_day")
    if day < ist_date(run.approved_at):
        raise AppError("sent_day")
    found = session.get(WagesSent, run.id) or WagesSent(run_id=run.id)
    found.sent_on, found.marked_by, found.marked_at = day, actor.user_id, now
    session.add(found)
    session.commit()
