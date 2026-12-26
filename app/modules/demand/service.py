"""Demands: DRAFT -> SUBMITTED -> ACCEPTED -> PARTLY_FILLED -> FILLED -> CLOSED, or CANCELLED."""

import re
from collections.abc import Collection, Sequence
from datetime import date, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.core.redact import remove_long_numbers
from app.modules.allocation.compliance import WageRules
from app.modules.allocation.models import WAGE_CLASSES
from app.modules.demand import repository
from app.modules.demand.models import (
    CORE_REASONS,
    FILLING,
    STATUSES,
    UNFINISHED,
    Demand,
    DemandLine,
)
from app.modules.demand.schemas import DemandInput, LineInput
from app.modules.industries import service as industries
from app.modules.workers.rules import SKILLS

PAGE = 50
MAX_LINES = 20
# A starting point only: the class in the state's notification decides. Staff check it on accepting.
USUAL_CLASS = {
    "machine_operator": "SEMI_SKILLED",
    "fitter": "SKILLED",
    "welder": "SKILLED",
    "electrician": "SKILLED",
    "driver": "SKILLED",
}


def usual_class(skill: str) -> str:
    return USUAL_CLASS.get(skill, "UNSKILLED")


# --- reading


def get(session: Session, actor: Actor, demand_id: int, lock: bool = False) -> Demand:
    actor.require("hr", "area_manager", "admin")
    demand = repository.get(session, actor, demand_id, lock)
    if demand is None:
        raise NotFound("demand_not_found")
    return demand


def lines(session: Session, demand_ids: Collection[int]) -> dict[int, list[DemandLine]]:
    """Call with demands returned by `get` or `search`, which check access."""
    return repository.lines(session, demand_ids)


def search(
    session: Session, actor: Actor, status: str = "", page: int = 1
) -> tuple[Sequence[Demand], bool]:
    """Unfinished demands by start date, unless a status is asked for."""
    actor.require("hr", "area_manager", "admin")
    unfinished = UNFINISHED if actor.role == "hr" else UNFINISHED[1:]
    statuses = (status,) if status in STATUSES else unfinished
    found = repository.search(session, actor, statuses, (page - 1) * PAGE, PAGE + 1)
    return found[:PAGE], len(found) > PAGE


def count_waiting(session: Session, actor: Actor) -> int:
    return repository.count_waiting(session, actor)


def open_places(session: Session, actor: Actor) -> dict[int, int]:
    """People still to find for accepted requests, by industry."""
    return repository.open_places(session, actor)


def replacement_of(session: Session, assignment_id: int) -> Demand | None:
    return repository.replacement_of(session, assignment_id)


# --- asking


def _line(data: LineInput) -> DemandLine:
    if data.skill not in SKILLS:
        raise AppError("skill_invalid")
    if not 1 <= data.quantity <= 2000:
        raise AppError("quantity_invalid")
    if data.monthly_wage is None or data.monthly_wage <= 0:
        raise AppError("amount_invalid")
    return DemandLine(
        skill=data.skill,
        wage_class=usual_class(data.skill),
        quantity=data.quantity,
        monthly_wage=data.monthly_wage,
    )


def _dates(data: DemandInput, today: date) -> date:
    if data.start_date is None or data.start_date < today:
        raise AppError("start_invalid")
    if data.end_date is not None and data.end_date < data.start_date:
        raise AppError("end_invalid")
    return data.start_date


def _core(data: DemandInput) -> tuple[bool, str | None, str]:
    """OSH Code s.57: core work needs one of the allowed exceptions, written down."""
    note = remove_long_numbers(data.core_note.strip()[:2000])
    if data.core_activity is None:
        raise AppError("core_needed")
    if not data.core_activity:
        return False, None, ""
    if data.core_reason not in CORE_REASONS or not note:
        raise AppError("core_reason_needed")
    if data.core_reason == "SURGE" and data.end_date is None:
        raise AppError("surge_end_needed")
    return True, data.core_reason, note


def _add(session: Session, actor: Actor, demand: Demand, line: DemandLine) -> tuple[Demand, bool]:
    session.add(demand)
    try:
        session.flush()
        line.demand_id = demand.id
        session.add(line)
        session.commit()
    except IntegrityError:  # sent twice at the same moment
        session.rollback()
        earlier = repository.by_client_key(session, actor.user_id, demand.client_key)
        if earlier is None:
            raise Conflict("replacement_exists") from None
        return earlier, False
    return demand, True


def _earlier(session: Session, actor: Actor, key: str) -> Demand | None:
    if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", key):
        raise AppError("request_failed")
    return repository.by_client_key(session, actor.user_id, key)


def create(session: Session, actor: Actor, data: DemandInput, now: datetime) -> tuple[Demand, bool]:
    """A draft with its first line. The same `client_key` again returns the first draft."""
    actor.require("hr", "area_manager", "admin")
    industry_id = actor.industry_id if actor.role == "hr" else data.industry_id
    industry = industries.get(session, actor, industry_id or 0)
    earlier = _earlier(session, actor, data.client_key)
    if earlier is not None:
        return earlier, False
    start = _dates(data, ist_date(now))
    core, core_reason, core_note = _core(data)
    demand = Demand(
        area_id=industry.area_id,
        industry_id=industry.id,
        start_date=start,
        end_date=data.end_date,
        note=remove_long_numbers(data.note.strip()[:2000]),
        core_activity=core,
        core_reason=core_reason,
        core_note=core_note,
        client_key=data.client_key,
        created_by=actor.user_id,
        created_at=now,
    )
    return _add(session, actor, demand, _line(data.line))


def create_replacement(
    session: Session,
    actor: Actor,
    replaces: int,
    original: DemandLine | None,
    industry_id: int,
    wage_class: str,
    data: DemandInput,
    now: datetime,
) -> Demand:
    """One person instead of another, sent at once. The allocation service has checked that the
    actor may see the person being replaced."""
    earlier = _earlier(session, actor, data.client_key)
    if earlier is not None:
        return earlier
    if repository.replacement_of(session, replaces) is not None:
        raise Conflict("replacement_exists")
    # The work is the same, so what was recorded about core activity still holds.
    first = repository.get(session, actor, original.demand_id) if original else None
    if first is not None:
        data = data.model_copy(
            update={
                "core_activity": first.core_activity,
                "core_reason": first.core_reason or "",
                "core_note": first.core_note,
                "end_date": first.end_date,
            }
        )
    industry = industries.get(session, actor, industry_id)
    start = _dates(data, ist_date(now))
    core, core_reason, core_note = _core(data)
    line = _line(data.line)
    line.wage_class = wage_class
    _check_wages(session, industry.area_id, [line], start, strict=False)
    demand = Demand(
        area_id=industry.area_id,
        industry_id=industry.id,
        status="SUBMITTED",
        start_date=start,
        end_date=data.end_date,
        note=remove_long_numbers(data.note.strip()[:2000]),
        core_activity=core,
        core_reason=core_reason,
        core_note=core_note,
        replaces_assignment_id=replaces,
        client_key=data.client_key,
        created_by=actor.user_id,
        created_at=now,
    )
    return _add(session, actor, demand, line)[0]


def _in(demand: Demand, *statuses: str) -> None:
    if demand.status not in statuses:
        raise Conflict("demand_moved_on")


def add_line(session: Session, actor: Actor, demand_id: int, data: LineInput) -> None:
    demand = get(session, actor, demand_id, lock=True)
    _in(demand, "DRAFT")
    if demand.replaces_assignment_id is not None:
        raise Conflict("replacement_one")
    if len(lines(session, [demand.id]).get(demand.id, [])) >= MAX_LINES:
        raise AppError("too_many_lines")
    line = _line(data)
    line.demand_id = demand.id
    session.add(line)
    session.commit()


def remove_line(session: Session, actor: Actor, demand_id: int, line_id: int) -> None:
    demand = get(session, actor, demand_id, lock=True)
    _in(demand, "DRAFT")
    for line in lines(session, [demand.id]).get(demand.id, []):
        if line.id == line_id:
            session.delete(line)
    session.commit()


def _check_wages(
    session: Session, area_id: int, items: Sequence[DemandLine], day: date, strict: bool
) -> None:
    """Industries are told at once about a wage that is too low. A missing or unverified figure is
    ours to repair, so it stops our staff (`strict`) and not the industry."""
    rules = WageRules(session)
    for line in items:
        problem = rules.problem(area_id, line.wage_class, line.monthly_wage, day)
        if problem and (strict or problem == "wage_below_minimum"):
            raise Conflict(problem)


def submit(session: Session, actor: Actor, demand_id: int, now: datetime) -> None:
    demand = get(session, actor, demand_id, lock=True)
    _in(demand, "DRAFT")
    items = lines(session, [demand.id]).get(demand.id, [])
    if not items:
        raise AppError("line_needed")
    if demand.start_date < ist_date(now):
        raise AppError("start_invalid")
    _check_wages(session, demand.area_id, items, demand.start_date, strict=False)
    demand.status, demand.status_reason = "SUBMITTED", None
    session.commit()


# --- our staff decide


def set_class(session: Session, actor: Actor, demand_id: int, line_id: int, name: str) -> None:
    actor.require("area_manager", "admin")
    demand = get(session, actor, demand_id, lock=True)
    _in(demand, "SUBMITTED")
    if name not in WAGE_CLASSES:
        raise AppError("request_failed")
    for line in lines(session, [demand.id]).get(demand.id, []):
        if line.id == line_id:
            line.wage_class = name
    session.commit()


def accept(session: Session, actor: Actor, demand_id: int, now: datetime) -> None:
    actor.require("area_manager", "admin")
    demand = get(session, actor, demand_id, lock=True)
    _in(demand, "SUBMITTED")
    items = lines(session, [demand.id]).get(demand.id, [])
    day = max(demand.start_date, ist_date(now))
    _check_wages(session, demand.area_id, items, day, strict=True)
    demand.status, demand.accepted_by, demand.accepted_at = "ACCEPTED", actor.user_id, now
    session.commit()


def _reason(text: str) -> str:
    text = remove_long_numbers(" ".join(text.split()))[:300]
    if not text:
        raise AppError("reason_missing")
    return text


def send_back(session: Session, actor: Actor, demand_id: int, reason: str) -> None:
    """The industry corrects it and sends it again. A replacement has nothing to edit, so it is
    cancelled instead and can be asked for again."""
    actor.require("area_manager", "admin")
    demand = get(session, actor, demand_id, lock=True)
    _in(demand, "SUBMITTED")
    demand.status_reason = _reason(reason)
    demand.status = "CANCELLED" if demand.replaces_assignment_id else "DRAFT"
    session.commit()


def stop(session: Session, actor: Actor, demand_id: int, reason: str) -> None:
    """No more people wanted: CLOSED if someone was assigned, otherwise CANCELLED."""
    demand = get(session, actor, demand_id, lock=True)
    _in(demand, *UNFINISHED, "FILLED")
    if demand.status not in ("DRAFT", "FILLED"):
        demand.status_reason = _reason(reason)
    filled = any(line.filled for line in lines(session, [demand.id]).get(demand.id, []))
    demand.status = "CLOSED" if filled else "CANCELLED"
    session.commit()


# --- for the allocation service, which commits


def lock_line(session: Session, actor: Actor, line_id: int) -> tuple[Demand, DemandLine]:
    """The demand lock makes everyone filling the same demand take turns."""
    line = repository.line(session, line_id)
    if line is None:
        raise NotFound("demand_not_found")
    demand = get(session, actor, line.demand_id, lock=True)
    line = repository.line(session, line_id, fresh=True)
    if line is None:
        raise NotFound("demand_not_found")
    return demand, line


def line_of(session: Session, line_id: int | None) -> DemandLine | None:
    return repository.line(session, line_id) if line_id else None


def fill(session: Session, demand: Demand, line: DemandLine, people: int) -> None:
    """Record people added to a locked line, or taken off it with a negative number."""
    line.filled += people
    items = lines(session, [demand.id])[demand.id]
    if demand.status in (*FILLING, "FILLED"):
        if all(item.filled == item.quantity for item in items):
            demand.status = "FILLED"
        else:
            demand.status = "PARTLY_FILLED" if any(i.filled for i in items) else "ACCEPTED"


def unfill(session: Session, line_id: int) -> None:
    line = repository.line(session, line_id)
    demand = repository.lock_any(session, line.demand_id) if line else None
    line = repository.line(session, line_id, fresh=True)
    if demand is not None and line is not None:
        fill(session, demand, line, -1)
