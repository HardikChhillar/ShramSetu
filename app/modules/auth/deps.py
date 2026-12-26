from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.crypto import same, sign
from app.core.db import get_session
from app.core.errors import Forbidden
from app.core.permissions import Actor
from app.modules.auth import service

SESSION_COOKIE = "session"
LOGIN_COOKIE = "login"
# Closed before the answer is sent, so that a slow phone does not hold a connection.
Db = Annotated[Session, Depends(get_session, scope="function")]


def signed_in(request: Request, session: Db) -> Actor:
    """Logged in, but may not have accepted the privacy notice yet."""
    actor = service.authenticate(session, request.cookies.get(SESSION_COOKIE), utcnow())
    request.state.actor = actor
    return actor


SignedIn = Annotated[Actor, Depends(signed_in)]


def current_actor(actor: SignedIn) -> Actor:
    if not actor.consented:
        raise Forbidden("consent_required")
    return actor


CurrentActor = Annotated[Actor, Depends(current_actor)]


def csrf_token(request: Request) -> str:
    return sign("csrf", request.cookies.get(SESSION_COOKIE, ""))


async def csrf_protect(request: Request) -> None:
    """Applied to the whole app: every request that can change something is checked."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise Forbidden("page_expired")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise Forbidden("page_expired")
    if SESSION_COOKIE not in request.cookies:
        return
    sent = request.headers.get("x-csrf-token")
    if sent is None and "form" in request.headers.get("content-type", ""):
        value = (await request.form()).get("csrf_token")
        sent = value if isinstance(value, str) else None
    if sent is None or not same(sent, csrf_token(request)):
        raise Forbidden("page_expired")


def set_cookie(response: Response, name: str, value: str, seconds: int) -> None:
    response.set_cookie(
        name,
        value,
        max_age=seconds,
        httponly=True,
        secure=get_settings().app_env == "production",
        samesite="lax",
    )
