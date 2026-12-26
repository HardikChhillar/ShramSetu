"""Users, areas and the audit trail. Admin only."""

from collections.abc import Sequence

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit
from app.core.audit import AuditLog
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.modules.auth import repository
from app.modules.auth.models import Area, User, UserArea
from app.modules.auth.schemas import UserInput
from app.modules.industries import service as industries

STATES = ("Haryana", "Rajasthan")
PAGE = 50


def areas(session: Session, actor: Actor) -> Sequence[Area]:
    actor.require("admin")
    return repository.areas(session)


def add_area(session: Session, actor: Actor, code: str, name: str, state: str) -> None:
    actor.require("admin")
    code, name = code.strip().upper(), name.strip()
    valid = code.isascii() and code.isalnum() and len(code) <= 32 and 2 <= len(name) <= 120
    if not valid or state not in STATES:
        raise AppError("area_invalid")
    session.add(Area(code=code, name=name, state=state))
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("area_exists") from exc


def users(
    session: Session, actor: Actor, text: str = "", role: str = "", page: int = 1
) -> tuple[Sequence[User], bool]:
    """One page of users, and whether there are more."""
    actor.require("admin")
    found = repository.search_users(session, text.strip(), role, (page - 1) * PAGE, PAGE + 1)
    return found[:PAGE], len(found) > PAGE


def user(session: Session, actor: Actor, user_id: int) -> tuple[User, frozenset[int]]:
    actor.require("admin")
    found = session.get(User, user_id)
    if found is None:
        raise NotFound("user_not_found")
    return found, frozenset(link.area_id for link in repository.user_areas(session, user_id))


def save_user(session: Session, actor: Actor, user_id: int | None, data: UserInput) -> User:
    actor.require("admin")
    target = session.get(User, user_id, with_for_update=True) if user_id else None
    if user_id and target is None:
        raise NotFound("user_not_found")
    # Worker accounts come from enrolment (M2), and staff never turn into workers or back.
    if (data.role == "worker") != (target is not None and target.role == "worker"):
        raise AppError("worker_by_enrolment")
    if target and target.id == actor.user_id and (data.role != "admin" or not data.is_active):
        raise Conflict("own_admin")
    if data.role in ("area_manager", "owner"):
        known = {area.id for area in repository.areas(session)}
        missing = data.role == "area_manager" and not data.area_ids
        if missing or not data.area_ids <= known:
            raise AppError("area_needed")
    if data.role == "hr" and data.industry_id not in industries.names(session):
        raise AppError("industry_needed")

    if target is None:
        target = User()
        session.add(target)
    else:
        if target.phone != data.phone or not data.is_active:
            repository.delete_user_sessions(session, target.id)
    target.phone, target.full_name = data.phone, data.full_name
    target.role, target.is_active = data.role, data.is_active
    target.industry_id = data.industry_id if data.role == "hr" else None
    try:
        session.flush()
        wanted = data.area_ids if data.role in ("area_manager", "owner") else frozenset()
        links = {link.area_id: link for link in repository.user_areas(session, target.id)}
        for area_id in links.keys() - wanted:
            session.delete(links[area_id])
        for area_id in wanted - links.keys():
            session.add(UserArea(user_id=target.id, area_id=area_id))
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("phone_taken") from exc
    return target


def audit_page(
    session: Session, actor: Actor, before_id: int | None
) -> tuple[list[tuple[AuditLog, str | None]], int | None]:
    """Newest first, with the actor's name, and the id to continue from."""
    actor.require("admin")
    rows = audit.latest(session, before_id, PAGE + 1)
    names = repository.user_names(session, {r.actor_user_id for r in rows if r.actor_user_id})
    shown = rows[:PAGE]
    following = shown[-1].id if len(rows) > PAGE else None
    return [(r, names.get(r.actor_user_id or 0)) for r in shown], following
