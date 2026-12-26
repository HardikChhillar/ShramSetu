from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.modules.schemes.models import Scheme


def everything(session: Session) -> Sequence[Scheme]:
    return session.scalars(select(Scheme).order_by(Scheme.name_en)).all()


def verified(session: Session) -> Sequence[Scheme]:
    query = select(Scheme).where(Scheme.status == "VERIFIED")
    return session.scalars(query.order_by(Scheme.name_en)).all()


def count_to_check(session: Session, before: datetime) -> int:
    old = or_(Scheme.status == "UNVERIFIED", Scheme.checked_at < before)
    return session.scalar(select(func.count(Scheme.id)).where(Scheme.status != "STOPPED", old)) or 0
