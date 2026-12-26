from collections.abc import Collection, Iterable, Sequence
from datetime import date

from sqlalchemy import ColumnElement, Select, Subquery, false, func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.workers.models import Document, Worker, code_sequence


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Staff access to worker records. Workers reach their own through `own_record`."""
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [Worker.area_id.in_(actor.area_ids)]
    return [false()]


def by_ids(session: Session, ids: Collection[int]) -> Sequence[Worker]:
    return session.scalars(select(Worker).where(Worker.id.in_(ids))).all()


def get(session: Session, actor: Actor, worker_id: int, lock: bool = False) -> Worker | None:
    query = select(Worker).where(Worker.id == worker_id, *visible(actor))
    return session.scalar(query.with_for_update() if lock else query)


def search(
    session: Session, actor: Actor, text: str, status: str, offset: int, limit: int
) -> Sequence[Worker]:
    query = select(Worker).where(*visible(actor))
    if status:
        query = query.where(Worker.status == status)
    if text:
        query = query.where(
            or_(
                Worker.full_name.icontains(text, autoescape=True),
                Worker.code.istartswith(text, autoescape=True),
            )
        )
    # The queue is first come, first served; everything else is by name.
    order = (Worker.id,) if status == "PENDING" else (Worker.full_name, Worker.id)
    return session.scalars(query.order_by(*order).offset(offset).limit(limit)).all()


def directory() -> Subquery:
    return select(Worker.id, Worker.code, Worker.full_name, Worker.home_state).subquery()


def available(
    session: Session,
    actor: Actor,
    area_id: int,
    skill: str,
    text: str,
    busy: Select[tuple[int]],
    limit: int,
) -> Sequence[Worker]:
    query = select(Worker).where(
        Worker.area_id == area_id,
        Worker.status == "VERIFIED",
        Worker.id.not_in(busy),
        *visible(actor),
    )
    if text:
        query = query.where(
            or_(
                Worker.full_name.icontains(text, autoescape=True),
                Worker.code.istartswith(text, autoescape=True),
            )
        )
    order = (Worker.skill != skill, Worker.full_name, Worker.id)
    return session.scalars(query.order_by(*order).limit(limit)).all()


def by_codes(session: Session, codes: Collection[str]) -> Sequence[Worker]:
    return session.scalars(select(Worker).where(Worker.code.in_(codes))).all()


def count_pending(session: Session, actor: Actor) -> int:
    query = select(func.count(Worker.id)).where(Worker.status == "PENDING", *visible(actor))
    return session.scalar(query) or 0


def count_verified(session: Session, actor: Actor) -> dict[int, int]:
    """By area."""
    rows = session.execute(
        select(Worker.area_id, func.count())
        .where(Worker.status == "VERIFIED", *visible(actor))
        .group_by(Worker.area_id)
    )
    return {area_id: people for area_id, people in rows}


def same_person(
    session: Session, people: Collection[tuple[date, str]]
) -> dict[tuple[date, str], list[int]]:
    """Worker ids by (birth date, lower-case name)."""
    name = func.lower(Worker.full_name)
    rows = session.execute(
        select(Worker.date_of_birth, name, Worker.id).where(
            tuple_(Worker.date_of_birth, name).in_(people)
        )
    )
    found: dict[tuple[date, str], list[int]] = {}
    for born, lowered, worker_id in rows:
        found.setdefault((born, lowered), []).append(worker_id)
    return found


def codes_in_use(session: Session, codes: Collection[str]) -> set[str]:
    return set(session.scalars(select(Worker.code).where(Worker.code.in_(codes))))


def new_codes(session: Session, count: int) -> Iterable[str]:
    numbers = session.scalars(
        select(code_sequence.next_value()).select_from(func.generate_series(1, count).alias("n"))
    )
    return [f"SS-{number:06}" for number in numbers]


def photo(session: Session, worker_id: int) -> Document | None:
    return session.scalar(
        select(Document).where(Document.worker_id == worker_id, Document.kind == "PHOTO")
    )
