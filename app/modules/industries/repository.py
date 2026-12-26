from collections.abc import Collection, Sequence

from sqlalchemy import ColumnElement, false, func, or_, select
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.modules.industries.models import Industry, code_sequence


def everything(session: Session) -> Sequence[Industry]:
    return session.scalars(select(Industry).order_by(Industry.name)).all()


def names(session: Session, ids: Collection[int] | None) -> dict[int, str]:
    query = select(Industry.id, Industry.name).order_by(Industry.name)
    if ids is not None:
        query = query.where(Industry.id.in_(ids))
    return {industry_id: name for industry_id, name in session.execute(query)}


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [Industry.area_id.in_(actor.area_ids)]
    if actor.role == "hr":
        return [Industry.id == actor.industry_id]
    return [false()]


def choices(session: Session, actor: Actor) -> Sequence[Industry]:
    return session.scalars(select(Industry).where(*visible(actor)).order_by(Industry.name)).all()


def get(session: Session, actor: Actor, industry_id: int) -> Industry | None:
    return session.scalar(select(Industry).where(Industry.id == industry_id, *visible(actor)))


def by_codes(session: Session, codes: Collection[str]) -> Sequence[Industry]:
    return session.scalars(select(Industry).where(Industry.code.in_(codes))).all()


def matching(
    session: Session, codes: Collection[str], names: Collection[str]
) -> Sequence[Industry]:
    """Industries with one of these codes or lower-case names, in any area."""
    return session.scalars(
        select(Industry).where(or_(Industry.code.in_(codes), func.lower(Industry.name).in_(names)))
    ).all()


def new_codes(session: Session, count: int) -> list[str]:
    series = func.generate_series(1, count).alias("n")
    numbers = session.scalars(select(code_sequence.next_value()).select_from(series))
    return [f"IND-{number:04}" for number in numbers]
