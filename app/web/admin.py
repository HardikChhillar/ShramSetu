from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Form, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError
from app.core.permissions import ROLES, Actor
from app.modules.auth import admin, privacy
from app.modules.auth.deps import CurrentActor, Db
from app.modules.auth.schemas import UserInput
from app.modules.industries import service as industries
from app.web.account import go
from app.web.render import render

router = APIRouter(prefix="/admin", include_in_schema=False)


@router.get("/users")
def users(
    request: Request,
    session: Db,
    actor: CurrentActor,
    q: str = "",
    role: str = "",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
) -> HTMLResponse:
    found, more = admin.users(session, actor, q, role, page)
    return render(
        request, "users.html", users=found, more=more, q=q, role=role, page=page, roles=ROLES
    )


def user_form(
    request: Request, session: Db, actor: Actor, user_id: int | None, values: Any, error: str = ""
) -> HTMLResponse:
    return render(
        request,
        "user.html",
        400 if error else 200,
        user_id=user_id,
        v=values,
        error=error,
        areas=admin.areas(session, actor),
        industries=industries.names(session),
        roles=["worker"] if values["role"] == "worker" else [r for r in ROLES if r != "worker"],
    )


@router.get("/users/new")
def new_user(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    blank = {"phone": "", "full_name": "", "role": "", "area_ids": [], "is_active": True}
    return user_form(request, session, actor, None, blank)


@router.get("/users/{user_id}")
def edit_user(request: Request, session: Db, actor: CurrentActor, user_id: int) -> HTMLResponse:
    user, area_ids = admin.user(session, actor, user_id)
    values = {
        "phone": user.phone,
        "full_name": user.full_name,
        "role": user.role,
        "area_ids": area_ids,
        "industry_id": user.industry_id,
        "is_active": user.is_active,
    }
    return user_form(request, session, actor, user_id, values)


# Decorators apply bottom-up, and "new" has to be matched before {user_id}.
@router.post("/users/{user_id}")
@router.post("/users/new")
def save_user(
    request: Request,
    session: Db,
    actor: CurrentActor,
    user_id: int | None = None,
    phone: Annotated[str, Form()] = "",
    full_name: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = "",
    area_ids: Annotated[list[int] | None, Form()] = None,
    industry_id: Annotated[str, Form()] = "",
    is_active: Annotated[bool, Form()] = False,
) -> Response:
    values = {
        "phone": phone,
        "full_name": full_name,
        "role": role,
        "area_ids": area_ids or [],
        "industry_id": int(industry_id) if industry_id.isdecimal() else None,
        "is_active": is_active,
    }
    try:
        admin.save_user(session, actor, user_id, UserInput.model_validate(values))
    except ValidationError:
        return user_form(request, session, actor, user_id, values, "user_invalid")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        return user_form(request, session, actor, user_id, values, exc.code)
    return go("/admin/users")


def areas_page(request: Request, session: Db, actor: Actor, error: str = "") -> HTMLResponse:
    found = admin.areas(session, actor)
    return render(
        request, "areas.html", 400 if error else 200, areas=found, states=admin.STATES, error=error
    )


@router.get("/areas")
def areas(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return areas_page(request, session, actor)


@router.post("/areas")
def add_area(
    request: Request,
    session: Db,
    actor: CurrentActor,
    code: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    state: Annotated[str, Form()] = "",
) -> Response:
    try:
        admin.add_area(session, actor, code, name, state)
    except AppError as exc:
        return areas_page(request, session, actor, exc.code)
    return go("/admin/areas")


@router.get("/requests")
def requests(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return render(request, "requests.html", items=privacy.all_requests(session, actor))


@router.post("/requests/{request_id}")
def close_request(
    session: Db,
    actor: CurrentActor,
    request_id: int,
    status: Annotated[str, Form()] = "",
    reply: Annotated[str, Form()] = "",
) -> Response:
    privacy.close(session, actor, request_id, status, reply, utcnow())
    return go("/admin/requests")


@router.get("/breaches")
def breaches(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    items = privacy.breaches(session, actor)
    return render(request, "breaches.html", items=items, today=ist_date(utcnow()))


@router.post("/breaches")
def log_breach(
    session: Db,
    actor: CurrentActor,
    found_on: Annotated[date, Form()],
    description: Annotated[str, Form()] = "",
    people: Annotated[str, Form()] = "",
) -> Response:
    count = int(people) if people.isdecimal() else None
    privacy.log_breach(session, actor, found_on, description, count)
    return go("/admin/breaches")


@router.post("/breaches/{breach_id}/informed")
def mark_informed(
    session: Db, actor: CurrentActor, breach_id: int, who: Annotated[str, Form()] = ""
) -> Response:
    privacy.mark_informed(session, actor, breach_id, who, utcnow())
    return go("/admin/breaches")


@router.get("/audit")
def audit_log(
    request: Request, session: Db, actor: CurrentActor, before: int | None = None
) -> HTMLResponse:
    rows, following = admin.audit_page(session, actor, before)
    return render(request, "audit.html", rows=rows, following=following)
