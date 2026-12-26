from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError, NotFound
from app.core.files import MAX_PHOTO, check_signature
from app.core.i18n import translate
from app.core.permissions import Actor
from app.integrations.storage import get_storage
from app.jobs import send_otp
from app.modules.auth import accounts
from app.modules.auth.deps import CurrentActor, Db, set_cookie
from app.modules.auth.service import OTP_LIFE
from app.modules.skillcheck import service as skillcheck
from app.modules.workers import service
from app.modules.workers.models import IDENTITY_KINDS, STATUSES
from app.modules.workers.rules import HOME_STATES, MINIMUM_AGE, SKILLS
from app.modules.workers.schemas import Decision
from app.web.account import go
from app.web.render import render

router = APIRouter(include_in_schema=False)
ENROL_COOKIE = "enrol"


# --- the details form, shared by enrolment and correction


def worker_form(
    full_name: Annotated[str, Form()] = "",
    day: Annotated[str, Form()] = "",
    month: Annotated[str, Form()] = "",
    year: Annotated[str, Form()] = "",
    skill: Annotated[str, Form()] = "",
    home_state: Annotated[str, Form()] = "",
    area_id: Annotated[str, Form()] = "",
) -> dict[str, str]:
    return {
        "full_name": full_name,
        "date_of_birth": f"{year}-{month.zfill(2)}-{day.zfill(2)}",
        "day": day,
        "month": month,
        "year": year,
        "skill": skill,
        "home_state": home_state,
        "area_id": area_id,
    }


FormValues = Annotated[dict[str, str], Depends(worker_form)]
Photo = Annotated[UploadFile | None, File()]


def photo_bytes(photo: UploadFile | None) -> bytes | None:
    # One byte over the limit is enough for the service to refuse it.
    return photo.file.read(MAX_PHOTO + 1) if photo else None


def area_of(values: Mapping[str, str]) -> int | None:
    return int(values["area_id"]) if values["area_id"].isdecimal() else None


def details_page(
    request: Request,
    session: Db,
    actor: Actor,
    values: Mapping[str, str],
    editing: bool,
    error: AppError | None = None,
) -> HTMLResponse:
    areas = accounts.area_names(session)
    if actor.role == "area_manager":
        areas = {key: name for key, name in areas.items() if key in actor.area_ids}
    this_year = ist_date(utcnow()).year
    return render(
        request,
        "worker_form.html",
        error.status if error else 200,
        v=values,
        error=error.code if error else "",
        editing=editing,
        areas=areas,
        skills=SKILLS,
        states=HOME_STATES,
        years=range(this_year - MINIMUM_AGE, this_year - 71, -1),
    )


# --- enrolment


@router.get("/enrol")
def own_form(request: Request, session: Db, actor: CurrentActor) -> Response:
    if actor.role != "worker" or actor.worker_id is not None:
        return go("/")
    return details_page(request, session, actor, {}, editing=False)


@router.post("/enrol")
def enrol_self(
    request: Request, session: Db, actor: CurrentActor, values: FormValues, photo: Photo = None
) -> Response:
    return save_new(request, session, actor, actor.user_id, values, photo, "/")


def save_new(
    request: Request,
    session: Db,
    actor: Actor,
    user_id: int,
    values: dict[str, str],
    photo: UploadFile | None,
    then: str,
) -> Response:
    try:
        worker = service.enrol(
            session,
            actor,
            user_id,
            values,
            area_of(values),
            photo_bytes(photo),
            get_storage(),
            utcnow(),
        )
    except AppError as exc:
        if exc.status in (403, 404, 409):
            raise
        return details_page(request, session, actor, values, editing=False, error=exc)
    return go(then.format(id=worker.id))


@router.get("/workers/enrol")
def phone_page(request: Request, actor: CurrentActor) -> HTMLResponse:
    actor.require("admin", "area_manager")
    return render(request, "enrol_phone.html")


@router.get("/workers/{worker_id}/phone")
def add_phone_page(
    request: Request, session: Db, actor: CurrentActor, worker_id: int
) -> HTMLResponse:
    worker = service.get(session, actor, worker_id)
    return render(request, "enrol_phone.html", worker=worker)


@router.post("/workers/{worker_id}/phone")
@router.post("/workers/enrol")
def ask_code(
    request: Request,
    session: Db,
    actor: CurrentActor,
    worker_id: int | None = None,
    phone: Annotated[str, Form()] = "",
) -> Response:
    worker = service.get(session, actor, worker_id) if worker_id else None
    try:
        challenge_id, token = accounts.ask_assisted(session, actor, phone, worker_id, utcnow())
    except AppError as exc:
        if exc.status == 403:
            raise
        return render(
            request, "enrol_phone.html", exc.status, error=exc.code, phone=phone, worker=worker
        )
    send_otp.send(challenge_id)
    response = go("/workers/enrol/code")
    set_cookie(response, ENROL_COOKIE, token, int(OTP_LIFE.total_seconds()))
    return response


def spoken_notice() -> list[str]:
    """Always Hindi, whatever language the staff member uses: it is recorded as the language in
    which the worker agreed."""
    return [translate("hi", f"consent.p{n}") for n in range(1, 5)]


@router.get("/workers/enrol/code")
def code_page(request: Request, actor: CurrentActor) -> Response:
    actor.require("admin", "area_manager")
    if ENROL_COOKIE not in request.cookies:
        return go("/workers/enrol")
    return render(request, "enrol_code.html", notice=spoken_notice())


@router.post("/workers/enrol/code")
def confirm_code(
    request: Request,
    session: Db,
    actor: CurrentActor,
    code: Annotated[str, Form()] = "",
    agreed: Annotated[bool, Form()] = False,
) -> Response:
    token = request.cookies.get(ENROL_COOKIE, "")
    try:
        user_id, worker_id = service.confirm_phone(session, actor, token, code, agreed, utcnow())
    except AppError as exc:
        if exc.status == 403:
            raise
        return render(
            request, "enrol_code.html", exc.status, error=exc.code, notice=spoken_notice()
        )
    response = go(f"/workers/{worker_id}" if worker_id else f"/workers/enrol/{user_id}")
    response.delete_cookie(ENROL_COOKIE)
    return response


@router.get("/workers/enrol/{user_id}")
def assisted_form(request: Request, session: Db, actor: CurrentActor, user_id: int) -> HTMLResponse:
    actor.require("admin", "area_manager")
    accounts.unenrolled_user(session, actor, user_id)
    return details_page(request, session, actor, {}, editing=False)


@router.post("/workers/enrol/{user_id}")
def enrol_assisted(
    request: Request,
    session: Db,
    actor: CurrentActor,
    user_id: int,
    values: FormValues,
    photo: Photo = None,
) -> Response:
    actor.require("admin", "area_manager")
    return save_new(request, session, actor, user_id, values, photo, "/workers/{id}")


# --- records


@router.get("/workers")
def search(
    request: Request,
    session: Db,
    actor: CurrentActor,
    q: str = "",
    status: str = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> HTMLResponse:
    found, more = service.search(session, actor, q, status, page)
    return render(
        request,
        "workers.html",
        workers=found,
        more=more,
        q=q,
        chosen=status,
        page=page,
        statuses=STATUSES,
        areas=accounts.area_names(session),
    )


def worker_page(
    request: Request, session: Db, actor: Actor, worker_id: int, error: AppError | None = None
) -> HTMLResponse:
    worker = service.get(session, actor, worker_id)
    return render(
        request,
        "worker.html",
        error.status if error else 200,
        error=error.code if error else "",
        w=worker,
        area=accounts.area_names(session)[worker.area_id],
        phone=accounts.worker_phones(session, [worker.id]).get(worker.id),
        photo=service.photo_url(session, actor, worker, utcnow()),
        same=service.possible_duplicates(session, actor, worker),
        identity_kinds=IDENTITY_KINDS,
        skill_checked=bool(skillcheck.checked(session, [worker])),
    )


@router.get("/workers/{worker_id}")
def profile(request: Request, session: Db, actor: CurrentActor, worker_id: int) -> HTMLResponse:
    return worker_page(request, session, actor, worker_id)


@router.post("/workers/{worker_id}")
def decide(
    request: Request,
    session: Db,
    actor: CurrentActor,
    worker_id: int,
    action: Annotated[str, Form()] = "",
    identity_kind: Annotated[str, Form()] = "",
    aadhaar_last4: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
) -> Response:
    decision = Decision(
        approve=action == "approve",
        identity_kind=identity_kind,
        aadhaar_last4=aadhaar_last4,
        reason=reason,
    )
    try:
        service.decide(session, actor, worker_id, decision, utcnow())
    except AppError as exc:
        if exc.status in (403, 404):
            raise
        session.rollback()
        return worker_page(request, session, actor, worker_id, exc)
    return go("/workers?status=PENDING")


@router.get("/workers/{worker_id}/edit")
def edit_page(request: Request, session: Db, actor: CurrentActor, worker_id: int) -> HTMLResponse:
    if actor.role == "worker" and actor.worker_id == worker_id:
        worker = service.own_record(session, actor)
    else:
        worker = service.get(session, actor, worker_id)
    if worker is None:
        raise AppError("worker_not_found")
    born = worker.date_of_birth
    values = {
        "full_name": worker.full_name,
        "day": str(born.day) if born else "",
        "month": str(born.month) if born else "",
        "year": str(born.year) if born else "",
        "skill": worker.skill,
        "home_state": worker.home_state,
        "area_id": str(worker.area_id),
    }
    return details_page(request, session, actor, values, editing=True)


@router.post("/workers/{worker_id}/edit")
def edit(
    request: Request,
    session: Db,
    actor: CurrentActor,
    worker_id: int,
    values: FormValues,
    photo: Photo = None,
) -> Response:
    try:
        service.update(
            session,
            actor,
            worker_id,
            values,
            area_of(values),
            photo_bytes(photo),
            get_storage(),
            utcnow(),
        )
    except AppError as exc:
        if exc.status in (403, 404, 409):
            raise
        session.rollback()
        return details_page(request, session, actor, values, editing=True, error=exc)
    return go("/" if actor.role == "worker" else f"/workers/{worker_id}")


@router.get("/files/{key:path}")
def private_file(actor: CurrentActor, key: str, expires: int = 0, signature: str = "") -> Response:
    check_signature(actor, key, expires, signature, utcnow())
    try:
        content = get_storage().read(key)
    except FileNotFoundError as exc:  # removed after the page was opened
        raise NotFound("page_not_found") from exc
    return Response(content, media_type="image/jpeg")
