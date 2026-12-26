from collections.abc import Collection, Sequence

from sqlalchemy import ColumnElement, false, func, select
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.skillcheck.models import SkillCheck


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Our staff only. A company never sees the answers."""
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [SkillCheck.area_id.in_(actor.area_ids)]
    return [false()]


def get(session: Session, actor: Actor, check_id: int, lock: bool = False) -> SkillCheck | None:
    query = select(SkillCheck).where(SkillCheck.id == check_id, *visible(actor))
    return session.scalar(query.with_for_update() if lock else query)


def latest(session: Session, worker_id: int) -> SkillCheck | None:
    return session.scalar(
        select(SkillCheck)
        .where(SkillCheck.worker_id == worker_id)
        .order_by(SkillCheck.id.desc())
        .limit(1)
    )


def waiting(session: Session, actor: Actor, offset: int, limit: int) -> Sequence[SkillCheck]:
    return session.scalars(
        select(SkillCheck)
        .where(SkillCheck.status == "SENT", *visible(actor))
        .order_by(SkillCheck.id)
        .offset(offset)
        .limit(limit)
    ).all()


def count_waiting(session: Session, actor: Actor) -> int:
    query = select(func.count()).where(SkillCheck.status == "SENT", *visible(actor))
    return session.scalar(query) or 0


def passed(session: Session, worker_ids: Collection[int]) -> set[tuple[int, str]]:
    query = select(SkillCheck.worker_id, SkillCheck.skill).where(
        SkillCheck.status == "PASSED", SkillCheck.worker_id.in_(worker_ids)
    )
    return {(worker_id, skill) for worker_id, skill in session.execute(query)}
