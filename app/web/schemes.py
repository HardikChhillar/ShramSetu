from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import utcnow
from app.core.errors import AppError
from app.modules.auth import accounts
from app.modules.auth.admin import STATES
from app.modules.auth.deps import CurrentActor, Db
from app.modules.schemes import service
from app.modules.schemes.models import ASKS, Scheme
from app.modules.workers.rules import HOME_STATES, SKILLS
from app.web.account import go
from app.web.demands import number
from app.web.render import render

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]
Many = Annotated[list[str] | None, Form()]
TEXTS = ("name_en", "help_en", "papers_en", "name_hi", "help_hi", "papers_hi", "source_url")
LISTS = ("home_states", "work_states", "skills", "asks")


@router.get("/schemes")
def schemes(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return render(request, "schemes.html", o=service.matches(session, actor, {}, utcnow()))


@router.post("/schemes")
def with_answers(
    request: Request,
    session: Db,
    actor: CurrentActor,
    BANK: Text = "",
    TAX: Text = "",
    RATION: Text = "",
    JAN_AADHAAR: Text = "",
    FAMILY_ID: Text = "",
) -> HTMLResponse:
    """Drawn at once instead of a redirect: the answers are not kept anywhere."""
    answers = {
        "BANK": BANK,
        "TAX": TAX,
        "RATION": RATION,
        "JAN_AADHAAR": JAN_AADHAAR,
        "FAMILY_ID": FAMILY_ID,
    }
    return render(request, "schemes.html", o=service.matches(session, actor, answers, utcnow()))


# --- admins


@router.get("/admin/schemes")
def everything(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    now = utcnow()
    found = service.everything(session, actor)
    old = {s.id for s in found if service.is_old(s, now)}
    return render(request, "scheme_list.html", found=found, old=old)


def scheme_form(
    name_en: Text = "",
    help_en: Text = "",
    papers_en: Text = "",
    name_hi: Text = "",
    help_hi: Text = "",
    papers_hi: Text = "",
    source_url: Text = "",
    min_age: Text = "",
    max_age: Text = "",
    max_wage: Text = "",
    home_states: Many = None,
    work_states: Many = None,
    skills: Many = None,
    asks: Many = None,
) -> dict[str, Any]:
    return {
        "name_en": name_en,
        "help_en": help_en,
        "papers_en": papers_en,
        "name_hi": name_hi,
        "help_hi": help_hi,
        "papers_hi": papers_hi,
        "source_url": source_url,
        "min_age": min_age,
        "max_age": max_age,
        "max_wage": max_wage,
        "home_states": home_states or [],
        "work_states": work_states or [],
        "skills": skills or [],
        "asks": asks or [],
    }


SchemeForm = Annotated[dict[str, Any], Depends(scheme_form)]


def form_page(
    request: Request,
    session: Db,
    values: dict[str, Any],
    scheme: Scheme | None = None,
    error: AppError | None = None,
    version: int = 0,
) -> HTMLResponse:
    checker = scheme.checked_by if scheme else None
    return render(
        request,
        "scheme_form.html",
        error.status if error else 200,
        error=error.code if error else "",
        v=values,
        s=scheme,
        version=version or (scheme.version if scheme else 0),
        old=scheme is not None and service.is_old(scheme, utcnow()),
        checker=accounts.names(session, [checker])[checker] if checker else "",
        home_states=HOME_STATES,
        work_states=STATES,
        skills=SKILLS,
        asks=list(ASKS),
    )


def current(scheme: Scheme) -> dict[str, Any]:
    values = {name: getattr(scheme, name) for name in TEXTS + LISTS}
    for name in ("min_age", "max_age"):
        age = getattr(scheme, name)
        values[name] = "" if age is None else str(age)
    return values | {"max_wage": "" if scheme.max_wage is None else f"{scheme.max_wage:f}"}


@router.get("/admin/schemes/new")
def new(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    actor.require("admin")
    return form_page(request, session, scheme_form())


@router.post("/admin/schemes/new")
def add(request: Request, session: Db, actor: CurrentActor, values: SchemeForm) -> Response:
    try:
        scheme = service.add(session, actor, service.parse(values, values))
    except AppError as exc:
        if exc.status == 403:
            raise
        return form_page(request, session, values, error=exc)
    return go(f"/admin/schemes/{scheme.id}")


@router.get("/admin/schemes/{scheme_id}")
def scheme(request: Request, session: Db, actor: CurrentActor, scheme_id: int) -> HTMLResponse:
    found = service.get(session, actor, scheme_id)
    return form_page(request, session, current(found), found)


@router.post("/admin/schemes/{scheme_id}")
def change(
    request: Request,
    session: Db,
    actor: CurrentActor,
    scheme_id: int,
    values: SchemeForm,
    version: Text = "",
) -> Response:
    try:
        data = service.parse(values, values)
        service.change(session, actor, scheme_id, number(version), data)
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        found = service.get(session, actor, scheme_id)
        return form_page(request, session, values, found, exc, number(version))
    return go(f"/admin/schemes/{scheme_id}")


@router.post("/admin/schemes/{scheme_id}/{action}")
def decide(
    request: Request,
    session: Db,
    actor: CurrentActor,
    scheme_id: int,
    action: str,
    version: Text = "",
    confirmed: Text = "",
) -> Response:
    try:
        if action == "verify":
            sure = confirmed == "yes"
            service.verify(session, actor, scheme_id, number(version), sure, utcnow())
        elif action == "stop":
            service.stop(session, actor, scheme_id)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        found = service.get(session, actor, scheme_id)
        return form_page(request, session, current(found), found, exc)
    return go("/admin/schemes")
