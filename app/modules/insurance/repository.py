from collections.abc import Collection, Sequence
from datetime import date

from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.core.permissions import Actor
from app.modules.insurance.models import InsurancePolicy as Policy


def visible(actor: Actor) -> list[ColumnElement[bool]]:
    """Staff access. Workers find what covers them through `covering`."""
    if actor.role == "admin":
        return []
    if actor.role == "area_manager":
        return [or_(Policy.area_id.in_(actor.area_ids), Policy.area_id.is_(None))]
    return [false()]


def _open() -> ColumnElement[bool]:
    """Neither stopped nor renewed."""
    later = aliased(Policy)
    return and_(~Policy.stopped, ~exists().where(later.renews_id == Policy.id))


def get(session: Session, actor: Actor, policy_id: int, lock: bool = False) -> Policy | None:
    query = select(Policy).where(Policy.id == policy_id, *visible(actor))
    return session.scalar(query.with_for_update() if lock else query)


def search(
    session: Session,
    actor: Actor,
    until: date | None,
    text: str,
    worker_ids: Collection[int],
    offset: int,
    limit: int,
) -> Sequence[Policy]:
    """With `until`, only open policies that end by then."""
    query = select(Policy).where(*visible(actor))
    if until:
        query = query.where(Policy.valid_to <= until, _open())
    if text:
        query = query.where(
            or_(
                Policy.number.istartswith(text, autoescape=True),
                Policy.insurer.icontains(text, autoescape=True),
                Policy.worker_id.in_(worker_ids),
            )
        )
    order = Policy.valid_to if until else Policy.valid_to.desc()
    return session.scalars(query.order_by(order, Policy.id).offset(offset).limit(limit)).all()


def count_ending(session: Session, actor: Actor, until: date) -> int:
    query = select(func.count()).where(Policy.valid_to <= until, _open(), *visible(actor))
    return session.scalar(query) or 0


def renewed(session: Session, ids: Collection[int]) -> dict[int, int]:
    """The policy that follows each of these, where there is one."""
    rows = session.execute(select(Policy.renews_id, Policy.id).where(Policy.renews_id.in_(ids)))
    return {old: new for old, new in rows if old is not None}


def covering(
    session: Session, worker_id: int, industry_id: int | None, today: date
) -> Sequence[Policy]:
    """What covers a worker today. Without a present job, only policies in their own name."""
    who = [Policy.worker_id == worker_id]
    if industry_id is not None:
        who += [Policy.industry_id == industry_id, Policy.area_id.is_(None)]
    return session.scalars(
        select(Policy)
        .where(or_(*who), ~Policy.stopped, Policy.valid_from <= today, Policy.valid_to >= today)
        .order_by(Policy.kind, Policy.id)
    ).all()


def lock_to_alert(
    session: Session, today: date, first: date, last: date, limit: int
) -> Sequence[Policy]:
    """Open policies that end by `first` without any alert, or by `last` without the last one."""
    return session.scalars(
        select(Policy)
        .where(
            Policy.valid_to >= today,
            or_(
                and_(Policy.valid_to <= first, Policy.alerted.is_(None)),
                and_(Policy.valid_to <= last, Policy.alerted == 30),
            ),
            _open(),
        )
        .order_by(Policy.id)
        .limit(limit)
        .with_for_update(skip_locked=True, of=Policy)
    ).all()
