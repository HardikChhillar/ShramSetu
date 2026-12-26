from datetime import date
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from app.core.clock import ist_date, utcnow
from app.core.i18n import LANGUAGES
from app.modules.allocation import compliance
from app.modules.allocation import service as allocation
from app.modules.attendance import register, service
from app.modules.auth.deps import CurrentActor, Db, set_cookie
from app.modules.dashboard import service as dashboard
from app.modules.demand import service as demand
from app.modules.housing import listing
from app.modules.housing import service as housing
from app.modules.insurance import service as insurance
from app.modules.payroll import bank
from app.modules.payroll import service as payroll
from app.modules.schemes import service as schemes
from app.modules.skillcheck import service as skillcheck
from app.modules.tickets import service as tickets
from app.modules.workers import service as workers
from app.web.render import HERE, render

router = APIRouter(include_in_schema=False)


@router.get("/lang/{lang}")
def set_language(lang: str, next: str = "/") -> RedirectResponse:
    parts = urlsplit(next)
    local = not parts.scheme and not parts.netloc and next.startswith("/") and "\\" not in next
    response = RedirectResponse(next if local else "/", status_code=303)
    if lang in LANGUAGES:
        set_cookie(response, "lang", lang, 31_536_000)
    return response


@router.get("/sw.js")
def service_worker() -> FileResponse:
    return FileResponse(
        HERE / "static/js/sw.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/offline")
def offline(request: Request) -> HTMLResponse:
    return render(request, "offline.html")


@router.get("/")
def home(request: Request, session: Db, actor: CurrentActor) -> Response:
    if actor.role == "worker" and actor.worker_id is None:
        return RedirectResponse("/enrol", status_code=303)
    now = utcnow()
    today = ist_date(now)
    first = dashboard.first_page(session, actor, now)
    alerts = compliance.overview(session, actor, today).alerts if actor.role == "admin" else None
    asked = demand.count_waiting(session, actor)
    sheets = register.count_waiting(session, actor)
    # How many are waiting behind a menu entry. None: this role does not have that work.
    waiting = {
        "waiting": workers.count_pending(session, actor),
        "skill_checks": skillcheck.count_waiting(session, actor),
        "tickets": tickets.count_unfinished(session, actor),
        "demands": asked,
        "fill": asked,
        "approve_days": sheets,
        "send_days": sheets or None,
        "disputes": register.count_disputes(session, actor),
        "wage_runs": payroll.count_waiting(session, actor),
        "bank": bank.count_waiting(session, actor),
        "places": listing.count_to_check(session, actor),
        "stays": housing.count_requests(session, actor),
        "policies": insurance.count_ending(session, actor, now),
        "schemes_admin": schemes.count_to_check(session, actor, now),
        "compliance": None if alerts is None else len(alerts),
    }
    return render(
        request,
        "home.html",
        figs=first.figures,
        days=first.days,
        shifts=service.own_shifts(session, actor, now),
        jobs=allocation.own_jobs(session, actor, today),
        worker=workers.own_record(session, actor),
        waiting=waiting,
        today=today,
    )


@router.get("/shifts")
def shifts(request: Request, session: Db, actor: CurrentActor, industry: str = "") -> HTMLResponse:
    names = service.visible_industries(session, actor)
    chosen = int(industry) if industry.isdecimal() and int(industry) in names else None
    data = service.live_board(session, actor, utcnow(), chosen)
    groups: dict[str, list[Any]] = {}
    for card in data.shifts:
        groups.setdefault(card.industry, []).append(card)
    return render(
        request, "shifts.html", board=data, groups=groups, industries=names, chosen=chosen
    )


@router.get("/shifts/{shift_id}/{work_date}")
def shift(
    request: Request, session: Db, actor: CurrentActor, shift_id: int, work_date: date
) -> HTMLResponse:
    now = utcnow()
    data = service.shift_people(session, actor, shift_id, work_date, now)
    return render(request, "shift.html", data=data, as_of=now)
