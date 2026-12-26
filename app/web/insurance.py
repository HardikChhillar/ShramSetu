from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.modules.auth.deps import CurrentActor, Db
from app.modules.industries import service as industries
from app.modules.insurance import service
from app.modules.insurance.models import KINDS
from app.modules.insurance.service import PolicyView
from app.web.account import go
from app.web.render import render

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]


@router.get("/insurance")
def policies(
    request: Request,
    session: Db,
    actor: CurrentActor,
    show: str = "ending",
    q: Annotated[str, Query(max_length=80)] = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> HTMLResponse:
    now = utcnow()
    if actor.role == "worker":
        return render(request, "my_cover.html", found=service.own_cover(session, actor, now))
    ending = show != "all"
    found, more = service.search(session, actor, ending, "" if ending else q, page, now)
    return render(request, "policies.html", found=found, more=more, page=page, ending=ending, q=q)


def form_page(
    request: Request,
    session: Db,
    actor: Actor,
    mode: str,
    values: dict[str, str],
    view: PolicyView | None = None,
    error: AppError | None = None,
) -> HTMLResponse:
    return render(
        request,
        "policy_form.html",
        error.status if error else 200,
        error=error.code if error else "",
        mode=mode,
        v=values,
        o=view,
        kinds=KINDS,
        covers=service.COVERS if actor.role == "admin" else service.COVERS[1:],
        industries=industries.choices(session, actor) if view is None else {},
    )


def policy_form(
    kind: Text = "",
    insurer: Text = "",
    number: Text = "",
    claim_phone: Text = "",
    valid_from: Text = "",
    valid_to: Text = "",
    covers: Text = "",
    industry_id: Text = "",
    worker_code: Text = "",
) -> dict[str, str]:
    return {
        "kind": kind,
        "insurer": insurer,
        "number": number,
        "claim_phone": claim_phone,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "covers": covers,
        "industry_id": industry_id,
        "worker_code": worker_code,
    }


PolicyForm = Annotated[dict[str, str], Depends(policy_form)]


@router.get("/insurance/new")
def new(request: Request, session: Db, actor: CurrentActor, worker: str = "") -> HTMLResponse:
    actor.require("admin", "area_manager")
    start = {"covers": "WORKER", "worker_code": worker[:32]} if worker else {}
    return form_page(request, session, actor, "new", start)


@router.post("/insurance/new")
def add(request: Request, session: Db, actor: CurrentActor, values: PolicyForm) -> Response:
    try:
        policy = service.add(session, actor, values)
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return form_page(request, session, actor, "new", values, error=exc)
    return go(f"/insurance/{policy.id}")


@router.get("/insurance/{policy_id}")
def policy(request: Request, session: Db, actor: CurrentActor, policy_id: int) -> HTMLResponse:
    view = service.get(session, actor, policy_id, utcnow())
    return render(request, "policy.html", o=view, can=service.can_change(actor, view.policy))


@router.post("/insurance/{policy_id}/stop")
def stop(session: Db, actor: CurrentActor, policy_id: int) -> Response:
    service.stop(session, actor, policy_id)
    return go(f"/insurance/{policy_id}")


def current(view: PolicyView, mode: str) -> dict[str, str]:
    p = view.policy
    values = {"kind": p.kind, "insurer": p.insurer, "claim_phone": p.claim_phone}
    if mode == "renew":
        return values | {"valid_from": (p.valid_to + timedelta(days=1)).isoformat()}
    dates = {"valid_from": p.valid_from.isoformat(), "valid_to": p.valid_to.isoformat()}
    return values | dates | {"number": p.number}


@router.get("/insurance/{policy_id}/{mode}")
def change_page(
    request: Request, session: Db, actor: CurrentActor, policy_id: int, mode: str
) -> HTMLResponse:
    if mode not in ("edit", "renew"):
        raise AppError("request_failed")
    view = service.get(session, actor, policy_id, utcnow())
    if not service.can_change(actor, view.policy):
        actor.require("admin")
    return form_page(request, session, actor, mode, current(view, mode), view)


@router.post("/insurance/{policy_id}/{mode}")
def change(
    request: Request,
    session: Db,
    actor: CurrentActor,
    policy_id: int,
    mode: str,
    values: PolicyForm,
) -> Response:
    try:
        if mode == "renew":
            policy_id = service.renew(session, actor, policy_id, values).id
        elif mode == "edit":
            service.change(session, actor, policy_id, values)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404) or mode not in ("edit", "renew"):
            raise
        session.rollback()
        view = service.get(session, actor, policy_id, utcnow())
        return form_page(request, session, actor, mode, values, view, exc)
    return go(f"/insurance/{policy_id}")
