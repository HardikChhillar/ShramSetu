"""Consent, requests about personal data, and the breach log."""

from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.modules.auth import repository
from app.modules.auth.models import REQUEST_KINDS, Breach, Consent, DataRequest

# Change this whenever the notice text changes: everyone is then asked again at their next page.
# "draft": the text has not yet been approved by the business (task.md, before code).
NOTICE_VERSION = "draft-5"


def record_consent(
    session: Session, user_id: int, language: str, now: datetime, assisted_by: int | None = None
) -> None:
    """Add consent to the current notice unless it is already there. The caller commits."""
    if repository.current_consent(session, user_id, NOTICE_VERSION) is None:
        session.add(
            Consent(
                user_id=user_id,
                version=NOTICE_VERSION,
                language=language,
                accepted_at=now,
                assisted_by=assisted_by,
            )
        )


def accept(session: Session, actor: Actor, language: str, now: datetime) -> None:
    record_consent(session, actor.user_id, language, now)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()  # double tap: already accepted


def consent(session: Session, actor: Actor) -> Consent | None:
    return repository.current_consent(session, actor.user_id, NOTICE_VERSION)


def withdraw(session: Session, actor: Actor, now: datetime) -> None:
    current = consent(session, actor)
    if current is not None:
        current.withdrawn_at = now
    repository.delete_user_sessions(session, actor.user_id)
    session.commit()


def own_requests(session: Session, actor: Actor) -> Sequence[DataRequest]:
    return repository.own_requests(session, actor.user_id)


def ask(session: Session, actor: Actor, kind: str, details: str, now: datetime) -> None:
    details = details.strip()
    if kind not in REQUEST_KINDS or len(details) > 2000:
        raise AppError("request_failed")
    if kind == "CORRECTION" and not details:
        raise AppError("details_needed")
    session.add(DataRequest(user_id=actor.user_id, kind=kind, details=details, created_at=now))
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("request_already_open") from exc


def all_requests(session: Session, actor: Actor) -> list[tuple[DataRequest, str]]:
    actor.require("admin")
    items = repository.all_requests(session, limit=200)
    names = repository.user_names(session, {item.user_id for item in items})
    return [(item, names[item.user_id]) for item in items]


def close(
    session: Session, actor: Actor, request_id: int, status: str, reply: str, now: datetime
) -> None:
    actor.require("admin")
    item = repository.lock_request(session, request_id)
    if item is None:
        raise NotFound("page_not_found")
    if item.status != "OPEN":
        raise Conflict("request_closed")
    if status not in ("DONE", "REFUSED"):
        raise AppError("request_failed")
    if not reply.strip():
        raise AppError("reply_needed")
    item.status, item.reply = status, reply.strip()[:2000]
    item.closed_at, item.closed_by = now, actor.user_id
    session.commit()


def breaches(session: Session, actor: Actor) -> Sequence[Breach]:
    actor.require("admin")
    return repository.breaches(session)


def log_breach(
    session: Session, actor: Actor, found_on: date, description: str, people: int | None
) -> None:
    actor.require("admin")
    if not description.strip() or (people is not None and people < 0):
        raise AppError("details_needed")
    session.add(Breach(found_on=found_on, description=description.strip(), people_affected=people))
    session.commit()


def mark_informed(session: Session, actor: Actor, breach_id: int, who: str, now: datetime) -> None:
    actor.require("admin")
    breach = session.get(Breach, breach_id, with_for_update=True)
    if breach is None:
        raise NotFound("page_not_found")
    if who == "board" and breach.board_informed_at is None:
        breach.board_informed_at = now
    elif who == "people" and breach.people_informed_at is None:
        breach.people_informed_at = now
    session.commit()
