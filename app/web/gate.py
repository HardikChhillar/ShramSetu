"""The gate: what a company chose, its devices, the tablet itself, and a worker's face."""

from typing import Annotated

from fastapi import APIRouter, Cookie, Form, Query, Request, Response
from fastapi.responses import HTMLResponse

from app.core.clock import utcnow
from app.core.errors import AppError
from app.core.i18n import translate
from app.core.permissions import Actor
from app.integrations.faces import get_face_reader
from app.modules.auth.deps import CurrentActor, Db, set_cookie
from app.modules.gate import service
from app.modules.gate.models import KINDS, METHODS
from app.modules.gate.router import GATE_COOKIE
from app.modules.industries import service as industries
from app.web.account import go
from app.web.attendance import choose_industry
from app.web.render import render
from app.web.workers import Photo, photo_bytes

router = APIRouter(include_in_schema=False)
Text = Annotated[str, Form()]
YEAR = 31_536_000


# --- set-up


def gate_page(
    request: Request,
    session: Db,
    actor: Actor,
    industry_id: int,
    error: AppError | None = None,
    new: tuple[str, str, str] | None = None,
) -> HTMLResponse:
    names = industries.choices(session, actor)
    return render(
        request,
        "gates.html",
        error.status if error else 200,
        error=error.code if error else "",
        names=names,
        g=service.overview(session, actor, industry_id, utcnow()) if industry_id else None,
        new=new,
        methods=METHODS,
        kinds=KINDS,
        allowed=service.ALLOWED,
    )


@router.get("/gates")
def gates(request: Request, session: Db, actor: CurrentActor, industry: str = "") -> HTMLResponse:
    actor.require("hr", "area_manager", "admin")
    chosen, _ = choose_industry(session, actor, industry)
    return gate_page(request, session, actor, chosen)


@router.post("/gates/{industry_id}")
def change(
    request: Request,
    session: Db,
    actor: CurrentActor,
    industry_id: int,
    action: Text = "",
    method: Text = "",
    kind: Text = "",
    name: Text = "",
) -> Response:
    try:
        if action == "method":
            service.choose(session, actor, industry_id, method)
        elif action == "device":
            device, key = service.add_device(session, actor, industry_id, kind, name, utcnow())
            # Shown on this answer only, never again.
            new = (device.name, device.kind, key)
            return gate_page(request, session, actor, industry_id, new=new)
        else:
            raise AppError("request_failed")
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        industries.get(session, actor, industry_id)
        return gate_page(request, session, actor, industry_id, exc)
    return go(f"/gates?industry={industry_id}")


@router.post("/gate-devices/{device_id}/stop")
def stop(session: Db, actor: CurrentActor, device_id: int) -> Response:
    return go(f"/gates?industry={service.stop_device(session, actor, device_id, utcnow())}")


@router.get("/gates/{industry_id}/people")
def numbers(
    request: Request,
    session: Db,
    actor: CurrentActor,
    industry_id: int,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> HTMLResponse:
    name, found, more = service.people(session, actor, industry_id, page, utcnow())
    return render(
        request,
        "gate_people.html",
        company=name,
        people=found,
        more=more,
        page=page,
        id=industry_id,
    )


# --- the tablet at the gate. Nobody is logged in here; the device has its own key.


@router.get("/gate")
def tablet(request: Request, session: Db, gate: Annotated[str, Cookie()] = "") -> HTMLResponse:
    try:
        device = service.device(session, gate, "FACE")
    except AppError as exc:
        return render(request, "gate_key.html", error=exc.code if gate else "")
    names = industries.names(session, [device.industry_id])
    return render(request, "gate.html", device=device, industry=names[device.industry_id])


@router.post("/gate")
def connect(request: Request, session: Db, key: Text = "") -> Response:
    try:
        service.device(session, key, "FACE")
    except AppError as exc:
        return render(request, "gate_key.html", exc.status, error=exc.code)
    response = go("/gate")
    set_cookie(response, GATE_COOKIE, key, YEAR)
    return response


# --- a worker's face


def face_page(
    request: Request, session: Db, actor: Actor, worker_id: int, error: AppError | None = None
) -> HTMLResponse:
    return render(
        request,
        "face.html",
        error.status if error else 200,
        error=error.code if error else "",
        s=service.face_state(session, actor, worker_id),
        # Always Hindi: it is read out to the worker.
        notice=[translate("hi", f"face.p{n}") for n in range(1, 5)],
    )


@router.get("/workers/{worker_id}/face")
def face(request: Request, session: Db, actor: CurrentActor, worker_id: int) -> HTMLResponse:
    return face_page(request, session, actor, worker_id)


@router.post("/workers/{worker_id}/face")
def save_face(
    request: Request,
    session: Db,
    actor: CurrentActor,
    worker_id: int,
    action: Text = "",
    agreed: Annotated[bool, Form()] = False,
    two_people: Annotated[bool, Form()] = False,
    photo: Photo = None,
) -> Response:
    try:
        if action == "delete":
            service.forget_face(session, actor, worker_id)
        else:
            service.face_state(session, actor, worker_id)
            content = photo_bytes(photo)
            service.register_face(
                session, actor, worker_id, agreed, two_people, content, get_face_reader(), utcnow()
            )
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return face_page(request, session, actor, worker_id, exc)
    return go(f"/workers/{worker_id}/face")


@router.get("/me/face")
def own_face(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return render(request, "my_face.html", s=service.own_face(session, actor))


@router.post("/me/face")
def forget_own(session: Db, actor: CurrentActor) -> Response:
    actor.require("worker")
    service.forget_own_face(session, actor)
    return go("/me/face")
