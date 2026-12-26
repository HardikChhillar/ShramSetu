from fastapi import APIRouter, Request, Response

from app.core.clock import utcnow
from app.core.errors import AppError
from app.jobs import send_otp
from app.modules.auth import service
from app.modules.auth.deps import (
    LOGIN_COOKIE,
    SESSION_COOKIE,
    CurrentActor,
    Db,
    SignedIn,
    set_cookie,
)
from app.modules.auth.schemas import Me, OtpRequest, OtpVerify

router = APIRouter(prefix="/api/v1", tags=["login"])


def start_login(request: Request, response: Response, session: Db, phone: str) -> None:
    ip = request.client.host if request.client else "unknown"
    challenge_id, token = service.request_otp(session, phone, ip, utcnow())
    send_otp.send(challenge_id)
    set_cookie(response, LOGIN_COOKIE, token, int(service.OTP_LIFE.total_seconds()))


def finish_login(request: Request, response: Response, session: Db, code: str) -> None:
    token = request.cookies.get(LOGIN_COOKIE)
    if token is None:
        raise AppError("otp_expired")
    session_token, life = service.verify_otp(session, token, code, utcnow())
    set_cookie(response, SESSION_COOKIE, session_token, int(life.total_seconds()))
    response.delete_cookie(LOGIN_COOKIE)


@router.post("/auth/otp", status_code=204)
def otp(request: Request, response: Response, session: Db, body: OtpRequest) -> None:
    start_login(request, response, session, body.phone)


@router.post("/auth/verify", status_code=204)
def verify(request: Request, response: Response, session: Db, body: OtpVerify) -> None:
    finish_login(request, response, session, body.code)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, session: Db, actor: SignedIn) -> None:
    service.logout(session, actor, request.cookies[SESSION_COOKIE])
    response.delete_cookie(SESSION_COOKIE)


@router.get("/me")
def me(actor: CurrentActor) -> Me:
    return Me(user_id=actor.user_id, name=actor.name, role=actor.role, consented=actor.consented)
