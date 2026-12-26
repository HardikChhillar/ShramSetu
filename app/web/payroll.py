"""Wage runs and bank details for payroll and admins, and a worker's own payslips."""

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.jobs import calculate_run, notify_bank
from app.modules.allocation.compliance import money
from app.modules.auth import accounts
from app.modules.auth.deps import CurrentActor, Db
from app.modules.industries import service as industries
from app.modules.payroll import bank, service
from app.modules.payroll.models import DEDUCTION_KINDS
from app.modules.workers import service as workers
from app.modules.workers.rules import parse_date
from app.web.account import go
from app.web.demands import number
from app.web.imports import download
from app.web.render import render

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]
Page = Annotated[int, Query(ge=1, le=100_000)]


def month_of(text: str) -> date:
    return parse_date(f"{text}-01") or service.last_month(ist_date(utcnow()))


def picked(items: list[str] | None) -> dict[int, int]:
    """Tick boxes that hold "id:version"."""
    chosen = {}
    for item in items or []:
        run_id, _, version = item.partition(":")
        chosen[number(run_id)] = number(version)
    return chosen


def month_page(
    request: Request, session: Db, actor: Actor, month: date, done: int = 0, error: str = ""
) -> HTMLResponse:
    runs, totals, names = service.of_month(session, actor, month)
    following = (month + timedelta(days=31)).replace(day=1)
    return render(
        request,
        "payroll.html",
        409 if error and not done else 200,
        error=error,
        done=done,
        month=month,
        before=(month - timedelta(days=1)).strftime("%Y-%m"),
        after=following.strftime("%Y-%m") if following < ist_date(utcnow()) else None,
        over=month <= service.last_month(ist_date(utcnow())),
        runs=runs,
        totals=totals,
        names=names,
        waiting=sum(r.status == "DRAFT" and r.calculated_at is None for r in runs),
        can_submit=[r.id for r in runs if r.status == "DRAFT" and not r.blocked],
        can_approve=[
            r.id for r in runs if r.status == "SUBMITTED" and r.submitted_by != actor.user_id
        ],
    )


@router.get("/payroll")
def month_view(request: Request, session: Db, actor: CurrentActor, month: str = "") -> HTMLResponse:
    return month_page(request, session, actor, month_of(month))


@router.post("/payroll")
def month_action(
    request: Request,
    session: Db,
    actor: CurrentActor,
    month: Text = "",
    action: Text = "",
    runs: Annotated[list[str] | None, Form()] = None,
) -> Response:
    on = month_of(month)
    try:
        if action == "start":
            for run_id in service.start_all(session, actor, on, utcnow()):
                calculate_run.send(run_id)
            return go(f"/payroll?month={on:%Y-%m}")
        done, problem = service.many(session, actor, action, picked(runs), utcnow())
    except AppError as exc:
        if exc.status == 403:
            raise
        session.rollback()
        return month_page(request, session, actor, on, error=exc.code)
    return month_page(request, session, actor, on, done, problem or "")


def run_page(
    request: Request,
    session: Db,
    actor: Actor,
    run_id: int,
    page: int,
    error: AppError | None = None,
) -> HTMLResponse:
    run = service.get(session, actor, run_id)
    people = service.people(session, run)
    named = {p["worker_id"] for p in run.problems if p["worker_id"]}
    who = {i for i in (run.submitted_by, run.approved_by) if i}
    return render(
        request,
        "run.html",
        error.status if error else 200,
        error=error.code if error else "",
        run=run,
        industry=industries.names(session)[run.industry_id],
        total=service.totals(session, run),
        sent=service.sent_on(session, [run.id]).get(run.id),
        today=ist_date(utcnow()),
        people=people[(page - 1) * service.PAGE : page * service.PAGE],
        page=page,
        pages=max(1, -(-len(people) // service.PAGE)),
        named=workers.get_many(session, named),
        staff=accounts.names(session, who),
        no_bank=len(service.without_bank(session, [s for _, s in people])),
    )


@router.get("/payroll/runs/{run_id}")
def one_run(
    request: Request, session: Db, actor: CurrentActor, run_id: int, page: Page = 1
) -> HTMLResponse:
    return run_page(request, session, actor, run_id, page)


@router.post("/payroll/runs/{run_id}")
def run_action(
    request: Request,
    session: Db,
    actor: CurrentActor,
    run_id: int,
    action: Text = "",
    version: Text = "",
    reason: Text = "",
    sent_on: Text = "",
) -> Response:
    now = utcnow()
    try:
        if action == "calculate":
            service.calculate(session, actor, run_id, now)
        elif action == "submit":
            service.submit(session, actor, run_id, number(version), now)
        elif action == "approve":
            service.approve(session, actor, run_id, number(version), now)
        elif action == "send_back":
            service.send_back(session, actor, run_id, reason)
        elif action == "sent":
            service.mark_sent(session, actor, run_id, parse_date(sent_on), now)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return run_page(request, session, actor, run_id, 1, exc)
    return go(f"/payroll/runs/{run_id}")


@router.get("/payroll/runs/{run_id}/register.csv")
def register_file(session: Db, actor: CurrentActor, run_id: int) -> Response:
    return download(service.wage_register(session, actor, run_id), f"wage-register-{run_id}.csv")


@router.post("/payroll/runs/{run_id}/bank-file")
def bank_file(session: Db, actor: CurrentActor, run_id: int) -> Response:
    return download(service.bank_file(session, actor, run_id), f"bank-file-{run_id}.csv")


def slip_page(
    request: Request,
    session: Db,
    actor: Actor,
    run_id: int,
    worker_id: int,
    error: AppError | None = None,
) -> HTMLResponse:
    return render(
        request,
        "payslip.html",
        error.status if error else 200,
        error=error.code if error else "",
        x=service.slip(session, actor, run_id, worker_id),
        kinds=DEDUCTION_KINDS,
        own=False,
    )


@router.get("/payroll/runs/{run_id}/{worker_id}")
def one_slip(
    request: Request, session: Db, actor: CurrentActor, run_id: int, worker_id: int
) -> HTMLResponse:
    return slip_page(request, session, actor, run_id, worker_id)


@router.post("/payroll/runs/{run_id}/{worker_id}")
def change_deduction(
    request: Request,
    session: Db,
    actor: CurrentActor,
    run_id: int,
    worker_id: int,
    action: Text = "",
    kind: Text = "",
    amount: Text = "",
    note: Text = "",
) -> Response:
    now = utcnow()
    try:
        if action == "add":
            service.add_deduction(session, actor, run_id, worker_id, kind, money(amount), note, now)
        elif action == "remove":
            service.remove_deduction(session, actor, run_id, worker_id, kind, now)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return slip_page(request, session, actor, run_id, worker_id, exc)
    return go(f"/payroll/runs/{run_id}/{worker_id}")


# --- bank details


def check_page(
    request: Request, session: Db, actor: Actor, page: int, error: AppError | None = None
) -> HTMLResponse:
    items, shared, more = bank.waiting(session, actor, page)
    return render(
        request,
        "bank_check.html",
        error.status if error else 200,
        error=error.code if error else "",
        items=items,
        shared=shared,
        more=more,
        page=page,
        people=workers.get_many(session, [i.worker_id for i in items]),
        staff=accounts.names(session, {i.added_by for i in items}),
    )


@router.get("/payroll/bank")
def bank_list(request: Request, session: Db, actor: CurrentActor, page: Page = 1) -> HTMLResponse:
    return check_page(request, session, actor, page)


@router.post("/payroll/bank")
def bank_decide(
    request: Request,
    session: Db,
    actor: CurrentActor,
    action: Text = "",
    accounts_chosen: Annotated[list[int] | None, Form(alias="accounts")] = None,
) -> Response:
    try:
        if action not in ("correct", "refuse"):
            raise AppError("request_failed")
        chosen = accounts_chosen or []
        for worker_id in bank.decide(session, actor, chosen, action == "correct", utcnow()):
            notify_bank.send(worker_id)
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return check_page(request, session, actor, 1, exc)
    return go("/payroll/bank")


def worker_bank_page(
    request: Request, session: Db, actor: Actor, worker_id: int, error: AppError | None = None
) -> HTMLResponse:
    return render(
        request,
        "worker_bank.html",
        error.status if error else 200,
        error=error.code if error else "",
        w=workers.get(session, actor, worker_id),
        items=bank.of_worker(session, actor, worker_id),
    )


@router.get("/workers/{worker_id}/bank")
def worker_bank(request: Request, session: Db, actor: CurrentActor, worker_id: int) -> HTMLResponse:
    return worker_bank_page(request, session, actor, worker_id)


@router.post("/workers/{worker_id}/bank")
def save_bank(
    request: Request,
    session: Db,
    actor: CurrentActor,
    worker_id: int,
    holder_name: Text = "",
    account_number: Text = "",
    account_again: Text = "",
    ifsc: Text = "",
) -> Response:
    try:
        bank.add(
            session, actor, worker_id, holder_name, account_number, account_again, ifsc, utcnow()
        )
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return worker_bank_page(request, session, actor, worker_id, exc)
    return go(f"/workers/{worker_id}/bank")


# --- the worker's side


@router.get("/my-pay")
def my_pay(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    slips = service.own_slips(session, actor)
    names = industries.names(session, {run.industry_id for _, run in slips})
    sent = service.sent_on(session, {run.id for _, run in slips})
    return render(request, "my_pay.html", slips=slips, names=names, sent=sent)


@router.get("/my-pay/{run_id}")
def my_slip(request: Request, session: Db, actor: CurrentActor, run_id: int) -> HTMLResponse:
    return render(
        request, "payslip.html", x=service.own_slip(session, actor, run_id), own=True, error=""
    )
