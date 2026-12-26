from collections.abc import Collection, Sequence
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.errors import NotFound
from app.core.permissions import Actor
from app.modules.industries import repository
from app.modules.industries.models import Industry


@dataclass(frozen=True)
class NewIndustry:
    name: str
    area_id: int
    code: str | None


def names(session: Session, ids: Collection[int] | None = None) -> dict[int, str]:
    """Industry names, all or some, for services to label records they have already scoped."""
    return repository.names(session, ids)


def get(session: Session, actor: Actor, industry_id: int) -> Industry:
    industry = repository.get(session, actor, industry_id)
    if industry is None:
        raise NotFound("industry_not_found")
    return industry


def choices(session: Session, actor: Actor) -> dict[int, str]:
    """The industries this person may act for."""
    return {industry.id: industry.name for industry in repository.choices(session, actor)}


def in_scope(session: Session, actor: Actor) -> Sequence[Industry]:
    """The industries this person may see, by name."""
    return repository.choices(session, actor)


def by_codes(session: Session, codes: Collection[str]) -> dict[str, Industry]:
    """For the import, which only admins run."""
    return {industry.code: industry for industry in repository.by_codes(session, codes)}


def everything(session: Session, actor: Actor) -> Sequence[Industry]:
    actor.require("admin")
    return repository.everything(session)


def taken(
    session: Session, codes: Collection[str], lower_names: Collection[str]
) -> tuple[set[str], set[tuple[int, str]]]:
    """Codes in use, and (area, lower-case name) pairs in use."""
    found = repository.matching(session, codes, lower_names)
    return {i.code for i in found}, {(i.area_id, i.name.lower()) for i in found}


def add_imported(session: Session, items: Sequence[NewIndustry]) -> list[int]:
    """The caller commits."""
    codes = iter(repository.new_codes(session, sum(item.code is None for item in items)))
    industries = [
        Industry(area_id=item.area_id, code=item.code or next(codes), name=item.name)
        for item in items
    ]
    session.add_all(industries)
    session.flush()
    return [industry.id for industry in industries]
