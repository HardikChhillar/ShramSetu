"""Demands, assigning people to them, and the people at work."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.jobs import notify_assignment
from app.modules.allocation import service as allocation
from app.modules.allocation.compliance import WageRules, cover, is_migrant, money
from app.modules.allocation.models import END_REASONS, WAGE_CLASSES
from app.modules.attendance import register
from app.modules.attendance.register import JOURNEY_DAYS
from app.modules.auth.deps import CurrentActor, Db
from app.modules.demand import service
from app.modules.demand.models import CORE_REASONS, FILLING, STATUSES, UNFINISHED
from app.modules.demand.schemas import DemandInput, LineInput
from app.modules.industries import service as industries
from app.modules.payroll import service as payroll
from app.modules.skillcheck import service as skillcheck
from app.modules.workers import service as workers
from app.modules.workers.rules import SKILLS, parse_date
from app.web.account import go
from app.web.render import render

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]
Page = Annotated[int, Query(ge=1, le=100_000)]


def number(text: str) -> int:
    return int(text) if text.isascii() and text.isdecimal() and len(text) < 7 else 0


def line_form(skill: Text = "", quantity: Text = "", monthly_wage: Text = "") -> LineInput:
    return LineInput(skill=skill, quantity=number(quantity), monthly_wage=money(monthly_wage))


LineForm = Annotated[LineInput, Depends(line_form)]


def demand_form(
    line: LineForm,
    industry_id: Text = "",
    start_date: Text = "",
    end_date: Text = "",
    core_activity: Text = "",
    core_reason: Text = "",
    core_note: Text = "",
    note: Text = "",
    client_key: Text = "",
) -> DemandInput:
    return DemandInput(
        industry_id=number(industry_id) or None,
        start_date=parse_date(start_date),
        end_date=parse_date(end_date),
        core_activity={"yes": True, "no": False}.get(core_activity),
        core_reason=core_reason,
        core_note=core_note,
        note=note,
        line=line,
        client_key=client_key,
    )


DemandForm = Annotated[DemandInput, Depends(demand_form)]


# --- demands


def new_page(
    request: Request,
    session: Db,
    actor: Actor,
    data: DemandInput | None = None,
    error: AppError | None = None,
) -> HTMLResponse:
    actor.require("hr", "area_manager", "admin")
    return render(
        request,
        "demand_new.html",
        error.status if error else 200,
        error=error.code if error else "",
        v=data or DemandInput(),
        client_key=data.client_key if data else str(uuid.uuid4()),
        industries=industries.choices(session, actor),
        skills=SKILLS,
        reasons=CORE_REASONS,
        today=ist_date(utcnow()),
    )


@router.get("/demands/new")
def new(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return new_page(request, session, actor)


@router.post("/demands/new")
def create(request: Request, session: Db, actor: CurrentActor, data: DemandForm) -> Response:
    try:
        demand, _ = service.create(session, actor, data, utcnow())
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return new_page(request, session, actor, data, exc)
    return go(f"/demands/{demand.id}")


@router.get("/demands")
def search(
    request: Request, session: Db, actor: CurrentActor, status: str = "", page: Page = 1
) -> HTMLResponse:
    found, more = service.search(session, actor, status, page)
    return render(
        request,
        "demands.html",
        demands=found,
        lines=service.lines(session, [d.id for d in found]),
        names=industries.names(session),
        more=more,
        page=page,
        chosen=status,
        statuses=STATUSES,
    )


def demand_page(
    request: Request, session: Db, actor: Actor, demand_id: int, error: AppError | None = None
) -> HTMLResponse:
    demand = service.get(session, actor, demand_id)
    lines = service.lines(session, [demand.id]).get(demand.id, [])
    people = allocation.on_demand(session, lines)
    rules = WageRules(session)
    day = max(demand.start_date, ist_date(utcnow()))
    old = demand.replaces_assignment_id
    replaced = allocation.get(session, actor, old) if old else None
    ids = {a.worker_id for found in people.values() for a in found}
    if replaced is not None:
        ids.add(replaced.worker_id)
    return render(
        request,
        "demand.html",
        error.status if error else 200,
        error=error.code if error else "",
        d=demand,
        lines=lines,
        people=people,
        replaced=replaced,
        workers=workers.get_many(session, ids),
        industry=industries.names(session)[demand.industry_id],
        minimum={n.id: rules.minimum(demand.area_id, n.wage_class, day) for n in lines},
        staff=actor.role != "hr",
        skills=SKILLS,
        classes=WAGE_CLASSES,
        filling=demand.status in FILLING,
        can_stop=demand.status in (*UNFINISHED, "FILLED"),
    )


@router.get("/demands/{demand_id}")
def one(request: Request, session: Db, actor: CurrentActor, demand_id: int) -> HTMLResponse:
    return demand_page(request, session, actor, demand_id)


@router.post("/demands/{demand_id}")
def act(
    request: Request,
    session: Db,
    actor: CurrentActor,
    demand_id: int,
    line: LineForm,
    action: Text = "",
    line_id: Text = "",
    wage_class: Text = "",
    reason: Text = "",
) -> Response:
    try:
        match action:
            case "add_line":
                service.add_line(session, actor, demand_id, line)
            case "remove_line":
                service.remove_line(session, actor, demand_id, number(line_id))
            case "submit":
                service.submit(session, actor, demand_id, utcnow())
            case "class":
                service.set_class(session, actor, demand_id, number(line_id), wage_class)
            case "accept":
                service.accept(session, actor, demand_id, utcnow())
            case "send_back":
                service.send_back(session, actor, demand_id, reason)
            case "stop":
                service.stop(session, actor, demand_id, reason)
            case _:
                raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return demand_page(request, session, actor, demand_id, exc)
    return go(f"/demands/{demand_id}")


# --- assigning


def assign_page(
    request: Request,
    session: Db,
    actor: Actor,
    line_id: int,
    q: str,
    error: AppError | None = None,
    picked: list[int] | None = None,
) -> HTMLResponse:
    now = utcnow()
    demand, line, people, problem = allocation.candidates(session, actor, line_id, q, now)
    return render(
        request,
        "assign.html",
        error.status if error else 200,
        error=error.code if error else problem,
        blocked=bool(problem),
        d=demand,
        n=line,
        people=people,
        picked=picked or [],
        skilled=skillcheck.checked(session, people),
        q=q,
        start=allocation.first_day(demand, ist_date(now)),
        industry=industries.names(session)[demand.industry_id],
    )


@router.get("/assign/{line_id}")
def choose(
    request: Request, session: Db, actor: CurrentActor, line_id: int, q: str = ""
) -> HTMLResponse:
    return assign_page(request, session, actor, line_id, q)


@router.post("/assign/{line_id}")
def assign(
    request: Request,
    session: Db,
    actor: CurrentActor,
    line_id: int,
    worker_ids: Annotated[list[int] | None, Form()] = None,
    start_date: Text = "",
    q: str = "",
) -> Response:
    chosen = worker_ids or []
    try:
        made = allocation.assign(session, actor, line_id, chosen, parse_date(start_date), utcnow())
    except AppError as exc:
        if exc.status in (403, 404) or exc.code == "demand_moved_on":
            raise
        session.rollback()
        return assign_page(request, session, actor, line_id, q, exc, chosen)
    for assignment_id in made:
        notify_assignment.send(assignment_id)
    line = service.line_of(session, line_id)
    return go(f"/demands/{line.demand_id}" if line else "/demands")


# --- people at work


@router.get("/assignments")
def people(
    request: Request,
    session: Db,
    actor: CurrentActor,
    q: str = "",
    industry: str = "",
    ended: bool = False,
    page: Page = 1,
) -> HTMLResponse:
    chosen = number(industry) or None
    today = ist_date(utcnow())
    found, more = allocation.search(session, actor, today, q, chosen, ended, page)
    return render(
        request,
        "assignments.html",
        items=found,
        workers=workers.get_many(session, {a.worker_id for a in found}),
        names=industries.choices(session, actor),
        more=more,
        page=page,
        q=q,
        chosen=chosen,
        ended=ended,
    )


@router.get("/assignments/journey")
def journey(
    request: Request,
    session: Db,
    actor: CurrentActor,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
) -> HTMLResponse:
    people, more = payroll.long_serving(session, actor, ist_date(utcnow()), page)
    return render(request, "journey.html", people=people, more=more, page=page)


def assignment_page(
    request: Request,
    session: Db,
    actor: Actor,
    assignment_id: int,
    error: AppError | None = None,
    data: DemandInput | None = None,
) -> HTMLResponse:
    found = allocation.get(session, actor, assignment_id)
    today = ist_date(utcnow())
    history = allocation.wage_history(session, found)
    monthly = allocation.wage_on(history, today)
    asked = service.replacement_of(session, found.id)
    person = workers.get_many(session, [found.worker_id])[found.worker_id]
    first = service.line_of(session, found.demand_line_id)
    return render(
        request,
        "assignment.html",
        error.status if error else 200,
        error=error.code if error else "",
        a=found,
        w=person,
        industry=industries.names(session)[found.industry_id],
        history=history,
        monthly=monthly,
        cover=cover(session, monthly, today),
        worked=register.days_worked(session, [found.worker_id], today).get(found.worker_id, 0),
        journey=JOURNEY_DAYS
        if is_migrant(session, found.area_id, person.home_state, monthly, today)
        else 0,
        over=found.cancelled or (found.end_date is not None and found.end_date < today),
        asked=asked,
        ask_core=first is None,
        v=data or DemandInput(),
        client_key=data.client_key if data and data.client_key else str(uuid.uuid4()),
        core_reasons=CORE_REASONS,
        reasons=[r for r in END_REASONS if r != "REPLACED"],
        staff=actor.role != "hr",
        today=today,
    )


@router.get("/assignments/{assignment_id}")
def person(request: Request, session: Db, actor: CurrentActor, assignment_id: int) -> HTMLResponse:
    return assignment_page(request, session, actor, assignment_id)


@router.post("/assignments/{assignment_id}")
def change(
    request: Request,
    session: Db,
    actor: CurrentActor,
    assignment_id: int,
    data: DemandForm,
    action: Text = "",
    day: Text = "",
    reason: Text = "",
) -> Response:
    now = utcnow()
    chosen: date | None = parse_date(day)
    try:
        if action == "replace":
            demand = allocation.ask_replacement(session, actor, assignment_id, data, now)
            return go(f"/demands/{demand.id}")
        if action == "end":
            allocation.end(session, actor, assignment_id, chosen, reason, now)
        elif action == "wage":
            wage = data.line.monthly_wage
            allocation.raise_wage(session, actor, assignment_id, wage, chosen, now)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return assignment_page(request, session, actor, assignment_id, exc, data)
    return go(f"/assignments/{assignment_id}")
