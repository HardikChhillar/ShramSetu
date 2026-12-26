"""Accounts of workers and owners, for the enrolment and import services."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy.orm import Session

from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor, Role
from app.modules.auth import repository, service
from app.modules.auth.models import User, UserArea
from app.modules.auth.privacy import record_consent


def area_names(session: Session) -> dict[int, str]:
    return {area.id: area.name for area in repository.areas(session)}


def area_states(session: Session) -> dict[int, str]:
    return {area.id: area.state for area in repository.areas(session)}


def area_lookup(session: Session) -> dict[str, int]:
    """Area id by lower-case code or name."""
    found = {}
    for area in repository.areas(session):
        found[area.name.lower()] = found[area.code.lower()] = area.id
    return found


def phones_in_use(session: Session, phones: Collection[str]) -> set[str]:
    return repository.phones_in_use(session, phones)


def worker_phones(session: Session, worker_ids: Collection[int]) -> dict[int, str]:
    return repository.worker_phones(session, worker_ids)


def names(session: Session, user_ids: Collection[int]) -> dict[int, str]:
    return repository.user_names(session, user_ids)


def phones(session: Session, user_ids: Collection[int]) -> dict[int, str]:
    """For other services, which decide who may see them."""
    return repository.user_phones(session, user_ids)


def owners(session: Session, area_ids: Collection[int] | None) -> dict[int, str]:
    """Active property owners, of some areas or of all."""
    return repository.owners(session, area_ids)


def owners_by_phone(session: Session, phones: Collection[str]) -> dict[str, int]:
    """For the import, which only admins run."""
    return repository.owners_by_phone(session, phones)


def staff(session: Session, area: int | Literal["all"] | None) -> dict[int, str]:
    """Names of active admins, with the area managers of one area, or of all, or none of them."""
    managers = repository.managers_of(session, area) if isinstance(area, int) else set()
    return {
        user.id: user.full_name
        for user in repository.staff(session)
        if user.role == "admin" or area == "all" or user.id in managers
    }


def admin_phones(session: Session, except_user: int | None) -> list[str]:
    return [
        user.phone
        for user in repository.staff(session)
        if user.role == "admin" and user.id != except_user
    ]


# --- a member of staff enrols someone who is standing with them


def ask_assisted(
    session: Session, actor: Actor, phone: str, worker_id: int | None, now: datetime
) -> tuple[int, str]:
    actor.require("admin", "area_manager")
    return service.request_otp(
        session, phone, f"user:{actor.user_id}", now, "ENROL", actor.user_id, worker_id
    )


def confirm_assisted(
    session: Session, actor: Actor, token: str, code: str, agreed: bool, now: datetime
) -> tuple[User, int | None]:
    """The worker read out their code and agreed to the notice. Returns their account, and the
    existing worker record it was asked for, if any. The caller commits."""
    actor.require("admin", "area_manager")
    if not agreed:
        raise AppError("consent_needed")
    challenge = service.check_code(session, token, code, now, "ENROL", actor.user_id)
    user = repository.user_by_phone(session, challenge.phone)
    if user is None:
        user = User(phone=challenge.phone, full_name="", role="worker")
        session.add(user)
    elif user.role != "worker" or user.worker_id is not None or not user.is_active:
        session.commit()  # the code is used up
        raise Conflict("phone_taken")
    user.enrolled_by = actor.user_id
    session.flush()
    record_consent(session, user.id, "hi", now, assisted_by=actor.user_id)
    return user, challenge.worker_id


def unenrolled_user(session: Session, actor: Actor, user_id: int) -> User:
    """The account whose worker record this person may now create."""
    own = actor.role == "worker" and actor.user_id == user_id
    user = session.get(User, user_id, with_for_update=True)
    staff = user is not None and (
        actor.role == "admin"
        or (actor.role == "area_manager" and user.enrolled_by == actor.user_id)
    )
    if user is None or user.role != "worker" or not (own or staff):
        raise NotFound("user_not_found")
    if user.worker_id is not None:
        raise Conflict("already_enrolled")
    return user


def rename(session: Session, worker_id: int, name: str) -> None:
    user = repository.user_by_worker(session, worker_id)
    if user is not None:
        user.full_name = name


# --- import


@dataclass(frozen=True)
class NewAccount:
    phone: str
    full_name: str
    role: Role
    worker_id: int | None = None
    industry_id: int | None = None
    area_id: int | None = None


def add_imported(session: Session, accounts: Sequence[NewAccount]) -> list[int]:
    """Each person is asked for consent at their first login. The caller commits."""
    users = [
        User(
            phone=a.phone,
            full_name=a.full_name,
            role=a.role,
            worker_id=a.worker_id,
            industry_id=a.industry_id,
        )
        for a in accounts
    ]
    session.add_all(users)
    session.flush()
    session.add_all(
        UserArea(user_id=user.id, area_id=account.area_id)
        for user, account in zip(users, accounts, strict=True)
        if account.area_id is not None
    )
    session.flush()
    return [user.id for user in users]
