"""Attendance sheets for industries, approval for our staff, and a worker's own days."""

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse
from starlette.datastructures import FormData

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError, Conflict
from app.core.permissions import Actor
from app.jobs import notify_day
from app.modules.attendance import register
from app.modules.attendance.models import CLAIMS, MARKS, SHEET_STATUSES
from app.modules.attendance.register import Mark
from app.modules.auth import accounts
from app.modules.auth.deps import CurrentActor, Db
from app.modules.imports.reading import MAX_FILE
from app.modules.industries import service as industries
from app.modules.workers import service as workers
from app.modules.workers.rules import parse_date
from app.web.account import go
from app.web.demands import number
from app.web.imports import download
from app.web.render import render

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]
Page = Annotated[int, Query(ge=1, le=100_000)]


def clock(text: str) -> time | None:
    try:
        return datetime.strptime(text, "%H:%M").time()  # noqa: DTZ007
    except ValueError:
        return None


# --- the industry's side


def choose_industry(session: Db, actor: Actor, asked: str) -> tuple[int, dict[int, str]]:
    names = industries.choices(session, actor)
    chosen = number(asked)
    return (chosen if chosen in names else next(iter(names), 0)), names


def day_page(
    request: Request,
    session: Db,
    actor: Actor,
    industry: str,
    day: str,
    error: AppError | None = None,
) -> HTMLResponse:
    actor.require("hr", "area_manager", "admin")
    now = utcnow()
    today = ist_date(now)
    chosen, names = choose_industry(session, actor, industry)
    on = min(parse_date(day) or today, today)
    return render(
        request,
        "attendance.html",
        error.status if error else 200,
        error=error.code if error else "",
        shifts=register.day_overview(session, actor, chosen, on, now) if chosen else [],
        names=names,
        chosen=chosen,
        blanks=register.blank_days(session, actor, chosen, on, now) if chosen else [],
        day=on,
        before=on - timedelta(days=1),
        after=on + timedelta(days=1) if on < today else None,
        today=today,
        marks=MARKS,
        codes=register.SHIFT_CODES,
    )


@router.get("/attendance")
def day_view(
    request: Request, session: Db, actor: CurrentActor, industry: str = "", day: str = ""
) -> HTMLResponse:
    return day_page(request, session, actor, industry, day)


@router.post("/attendance")
def set_shift(
    request: Request,
    session: Db,
    actor: CurrentActor,
    industry_id: Text = "",
    code: Text = "",
    start: Text = "",
    end: Text = "",
) -> Response:
    try:
        register.set_shift(session, actor, number(industry_id), code, clock(start), clock(end))
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return day_page(request, session, actor, industry_id, "", exc)
    return go(f"/attendance?industry={number(industry_id)}")


def upload_page(
    request: Request, session: Db, actor: Actor, industry: str, status: int = 200, **more: Any
) -> HTMLResponse:
    actor.require("hr", "area_manager", "admin")
    chosen, names = choose_industry(session, actor, industry)
    context = {"error": "", "problems": [], "count": 0, "sent": 0, **more}
    return render(request, "attendance_upload.html", status, names=names, chosen=chosen, **context)


@router.get("/attendance/upload")
def upload_form(
    request: Request, session: Db, actor: CurrentActor, industry: str = "", sent: int = 0
) -> HTMLResponse:
    return upload_page(request, session, actor, industry, sent=sent)


@router.get("/attendance/template.csv")
def template(actor: CurrentActor) -> Response:
    actor.require("hr", "area_manager", "admin")
    return download(register.TEMPLATE.encode("utf-8-sig"), "attendance-template.csv")


@router.post("/attendance/upload")
def upload(
    request: Request,
    session: Db,
    actor: CurrentActor,
    industry_id: Text = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> Response:
    actor.require("hr", "area_manager", "admin")
    content = file.file.read(MAX_FILE + 1) if file else b""
    name = (file.filename if file else None) or ""
    try:
        sent, problems = register.upload(
            session, actor, number(industry_id), name, content, utcnow()
        )
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return upload_page(request, session, actor, industry_id, exc.status, error=exc.code)
    if problems:
        return upload_page(
            request,
            session,
            actor,
            industry_id,
            400,
            error="upload_problems",
            problems=problems[:100],
            count=len(problems),
        )
    return go(f"/attendance/upload?industry={number(industry_id)}&sent={sent}")


# --- approval


def queue_page(
    request: Request,
    session: Db,
    actor: Actor,
    status: str,
    page: int,
    done: int = 0,
    error: str = "",
) -> HTMLResponse:
    found, more = register.queue(session, actor, status, page)
    return render(
        request,
        "attendance_queue.html",
        409 if error and not done else 200,
        error=error,
        done=done,
        sheets=found,
        totals=register.totals(session, found),
        names=industries.names(session),
        shifts=register.shift_codes(session, actor),
        chosen=status if status in SHEET_STATUSES else "SUBMITTED",
        statuses=SHEET_STATUSES,
        marks=MARKS,
        more=more,
        page=page,
    )


@router.get("/attendance/queue")
def queue(
    request: Request, session: Db, actor: CurrentActor, status: str = "", page: Page = 1
) -> HTMLResponse:
    return queue_page(request, session, actor, status, page)


@router.post("/attendance/queue")
def approve_many(
    request: Request,
    session: Db,
    actor: CurrentActor,
    sheets: Annotated[list[str] | None, Form()] = None,
) -> Response:
    chosen = {}
    for item in sheets or []:
        sheet_id, _, version = item.partition(":")
        chosen[number(sheet_id)] = number(version)
    try:
        done, problem = register.approve(session, actor, chosen, utcnow())
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return queue_page(request, session, actor, "", 1, error=exc.code)
    return queue_page(request, session, actor, "", 1, done, problem or "")


# --- disputes


@router.get("/disputes")
def disputes(
    request: Request, session: Db, actor: CurrentActor, answered: bool = False, page: Page = 1
) -> HTMLResponse:
    found, more = register.disputes(session, actor, answered, page)
    return render(
        request,
        "disputes.html",
        items=found,
        people=workers.get_many(session, {d.worker_id for d in found}),
        names=industries.names(session),
        answered=answered,
        more=more,
        page=page,
    )


def person_day(
    request: Request,
    session: Db,
    actor: Actor,
    worker_id: int,
    work_date: date,
    error: AppError | None = None,
) -> HTMLResponse:
    actor.require("hr", "area_manager", "admin")
    found = register.day(session, actor, worker_id, work_date, utcnow())
    staff = actor.role != "hr"
    missing = register.approved_shifts(session, actor, found) if found.mark is None else []
    approved = found.sheet is not None and found.sheet.status == "APPROVED"
    return render(
        request,
        "day.html",
        error.status if error else 200,
        error=error.code if error else "",
        d=found,
        w=workers.get_many(session, [worker_id])[worker_id],
        industry=industries.names(session)[found.industry_id],
        who=accounts.names(session, {c.actor_user_id for c in found.corrections}),
        marks=MARKS,
        missing=missing,
        approved=approved,
        can_change=staff and (approved or bool(missing)),
        staff=staff,
    )


@router.get("/attendance/day/{worker_id}/{work_date}")
def one_day(
    request: Request, session: Db, actor: CurrentActor, worker_id: int, work_date: date
) -> HTMLResponse:
    return person_day(request, session, actor, worker_id, work_date)


@router.post("/attendance/day/{worker_id}/{work_date}")
def change_day(
    request: Request,
    session: Db,
    actor: CurrentActor,
    worker_id: int,
    work_date: date,
    action: Text = "",
    status: Text = "",
    overtime: Text = "",
    shift_id: Text = "",
    reason: Text = "",
) -> Response:
    now, shift = utcnow(), number(shift_id) or None
    try:
        if action == "correct":
            value = register.mark(status, overtime)
            register.correct(session, actor, worker_id, work_date, value, shift, reason, now)
        elif action == "accept":
            value = register.mark(status, overtime)
            register.decide(session, actor, worker_id, work_date, value, shift, reason, now)
        elif action == "refuse":
            register.decide(session, actor, worker_id, work_date, None, None, reason, now)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return person_day(request, session, actor, worker_id, work_date, exc)
    notify_day.send(worker_id)
    return go(f"/attendance/day/{worker_id}/{work_date}")


# --- one sheet


def sheet_page(
    request: Request,
    session: Db,
    actor: Actor,
    shift_id: int,
    work_date: date,
    page: int,
    error: AppError | None = None,
) -> HTMLResponse:
    found = register.open_sheet(session, actor, shift_id, work_date, page, utcnow())
    sheet = found.sheet
    return render(
        request,
        "sheet.html",
        error.status if error else 200,
        error=error.code if error else "",
        s=found,
        marks=MARKS,
        approved=sheet is not None and sheet.status == "APPROVED",
        started=found.starts_at <= utcnow(),
        can_approve=actor.role != "hr"
        and sheet is not None
        and sheet.status == "SUBMITTED"
        and sheet.submitted_by != actor.user_id,
    )


@router.get("/attendance/{shift_id}/{work_date}")
def sheet(
    request: Request,
    session: Db,
    actor: CurrentActor,
    shift_id: int,
    work_date: date,
    page: Page = 1,
) -> HTMLResponse:
    return sheet_page(request, session, actor, shift_id, work_date, page)


async def form_fields(request: Request) -> FormData:
    return await request.form()


def marks_from(form: Mapping[str, Any]) -> dict[int, Mark | None]:
    """Fields m-<worker id> and o-<worker id>. An empty mark means "not on this shift"."""
    found: dict[int, Mark | None] = {}
    for name, value in form.items():
        if name.startswith("m-") and (worker_id := number(name[2:])):
            hours = str(form.get(f"o-{worker_id}", ""))
            found[worker_id] = register.mark(str(value), hours) if value else None
    return found


@router.post("/attendance/{shift_id}/{work_date}")
def save_sheet(
    request: Request,
    session: Db,
    actor: CurrentActor,
    shift_id: int,
    work_date: date,
    form: Annotated[FormData, Depends(form_fields)],
    page: Page = 1,
) -> Response:
    action = str(form.get("action", ""))
    sheet_id, version = number(str(form.get("sheet", ""))), number(str(form.get("version", "")))
    try:
        if action == "send":
            register.send(session, actor, shift_id, work_date, marks_from(form), utcnow())
        elif action == "approve":
            _, problem = register.approve(session, actor, {sheet_id: version}, utcnow())
            if problem:
                raise Conflict(problem)
            return go("/attendance/queue")
        elif action == "send_back":
            reason = str(form.get("reason", ""))
            register.send_back(session, actor, sheet_id, version, reason)
            return go("/attendance/queue")
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return sheet_page(request, session, actor, shift_id, work_date, page, exc)
    found = register.open_sheet(session, actor, shift_id, work_date, page, utcnow())
    if page < found.pages:
        return go(f"/attendance/{shift_id}/{work_date}?page={page + 1}")
    return go(f"/attendance?industry={found.shift.industry_id}&day={work_date}")


# --- the worker's side


@router.get("/my-days")
def my_days(request: Request, session: Db, actor: CurrentActor, month: str = "") -> HTMLResponse:
    now = utcnow()
    today = ist_date(now)
    first = (parse_date(f"{month}-01") or today).replace(day=1)
    data = register.own_month(session, actor, first, now)
    following = (first + timedelta(days=31)).replace(day=1)
    return render(
        request,
        "my_days.html",
        m=data,
        before=(first - timedelta(days=1)).strftime("%Y-%m"),
        after=following.strftime("%Y-%m") if following <= today else None,
    )


def own_day_page(
    request: Request, session: Db, actor: Actor, work_date: date, error: AppError | None = None
) -> HTMLResponse:
    actor.require("worker")
    found = register.day(session, actor, actor.worker_id or 0, work_date, utcnow())
    current = found.mark.status if found.mark else ""
    return render(
        request,
        "my_day.html",
        error.status if error else 200,
        error=error.code if error else "",
        d=found,
        industry=industries.names(session)[found.industry_id],
        claims=[c for c in CLAIMS if c != current and (found.mark or c != "OVERTIME")],
    )


@router.get("/my-days/{work_date}")
def own_day(request: Request, session: Db, actor: CurrentActor, work_date: date) -> HTMLResponse:
    return own_day_page(request, session, actor, work_date)


@router.post("/my-days/{work_date}")
def dispute(
    request: Request,
    session: Db,
    actor: CurrentActor,
    work_date: date,
    claim: Text = "",
    note: Text = "",
) -> Response:
    try:
        register.dispute(session, actor, work_date, claim, note, utcnow())
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return own_day_page(request, session, actor, work_date, exc)
    return go(f"/my-days/{work_date}")
