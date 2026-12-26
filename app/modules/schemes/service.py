"""Government schemes: rules kept by admins, and which of them may fit a worker.

The result is a hint and never a promise. Matching uses only what we already hold and the answers
given on the page, which are not stored.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.modules.allocation import service as allocation
from app.modules.allocation.compliance import money
from app.modules.auth import accounts
from app.modules.auth.admin import STATES
from app.modules.schemes import repository
from app.modules.schemes.models import ASKS, Scheme
from app.modules.workers import service as workers
from app.modules.workers.rules import HOME_STATES, SKILLS

CHECK_AGAIN = timedelta(days=180)


# --- matching


@dataclass(frozen=True)
class Person:
    """None is what we do not know."""

    age: int | None = None
    wage: Decimal | None = None
    home_state: str | None = None
    work_state: str | None = None
    skill: str | None = None
    answers: Mapping[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class Match:
    scheme: Scheme
    failed: list[str]  # rules that do not fit
    unknown: list[str]  # rules we cannot decide


def age_on(born: date, today: date) -> int:
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def rules_of(scheme: Scheme) -> list[str]:
    """The rules that a scheme sets."""
    found = []
    if scheme.min_age is not None or scheme.max_age is not None:
        found.append("AGE")
    if scheme.max_wage is not None:
        found.append("WAGE")
    for key, allowed in (
        ("HOME", scheme.home_states),
        ("WORK", scheme.work_states),
        ("SKILL", scheme.skills),
    ):
        if allowed:
            found.append(key)
    return found + [key for key in ASKS if key in scheme.asks]


def _fits(scheme: Scheme, rule: str, person: Person) -> bool | None:
    if rule == "AGE":
        low, high = scheme.min_age, scheme.max_age
        if person.age is None:
            return None
        return (low is None or person.age >= low) and (high is None or person.age <= high)
    if rule == "WAGE":
        if person.wage is None or scheme.max_wage is None:
            return None
        return person.wage <= scheme.max_wage
    if rule == "HOME":
        return None if person.home_state is None else person.home_state in scheme.home_states
    if rule == "WORK":
        return None if person.work_state is None else person.work_state in scheme.work_states
    if rule == "SKILL":
        return None if person.skill is None else person.skill in scheme.skills
    answer = person.answers.get(rule)
    return None if answer is None else answer == ASKS[rule]


def match(scheme: Scheme, person: Person) -> Match:
    results = {rule: _fits(scheme, rule, person) for rule in rules_of(scheme)}
    return Match(
        scheme,
        [rule for rule, fits in results.items() if fits is False],
        [rule for rule, fits in results.items() if fits is None],
    )


@dataclass(frozen=True)
class Matches:
    may: list[Match]
    ask: list[Match]  # something is still unknown
    other: list[Match]
    questions: list[str]
    answers: Mapping[str, bool]


def matches(session: Session, actor: Actor, answers: Mapping[str, str], now: datetime) -> Matches:
    """For the worker who asks. Nothing is written."""
    actor.require("worker")
    worker, today = workers.own_record(session, actor), ist_date(now)
    if worker is None:
        raise AppError("enrol_first")
    given = {key: answers[key] == "yes" for key in ASKS if answers.get(key) in ("yes", "no")}
    jobs = [j for j in allocation.own_jobs(session, actor, today) if j.start_date <= today]
    job = jobs[0] if jobs else None
    person = Person(
        age=age_on(worker.date_of_birth, today) if worker.date_of_birth else None,
        wage=job.monthly if job else None,
        home_state=worker.home_state,
        work_state=accounts.area_states(session)[worker.area_id] if job else None,
        skill=worker.skill,
        answers=given,
    )
    found = [match(scheme, person) for scheme in repository.verified(session)]
    # A question is worth asking only if nothing else rules the scheme out.
    useful = {key for m in found if all(rule in ASKS for rule in m.failed) for key in m.scheme.asks}
    return Matches(
        may=[m for m in found if not m.failed and not m.unknown],
        ask=[m for m in found if not m.failed and m.unknown],
        other=[m for m in found if m.failed],
        questions=[key for key in ASKS if key in useful],
        answers=given,
    )


# --- admins keep the rules


def everything(session: Session, actor: Actor) -> Sequence[Scheme]:
    actor.require("admin")
    return repository.everything(session)


def is_old(scheme: Scheme, now: datetime) -> bool:
    return scheme.checked_at is not None and scheme.checked_at < now - CHECK_AGAIN


def count_to_check(session: Session, actor: Actor, now: datetime) -> int:
    """Never checked, changed since, or checked too long ago."""
    if actor.role != "admin":
        return 0
    return repository.count_to_check(session, now - CHECK_AGAIN)


def get(session: Session, actor: Actor, scheme_id: int, lock: bool = False) -> Scheme:
    actor.require("admin")
    found = session.get(Scheme, scheme_id, with_for_update=lock or None)
    if found is None:
        raise NotFound("scheme_not_found")
    return found


def _age(text: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if not (text.isascii() and text.isdecimal() and int(text) <= 120):
        raise AppError("ages_invalid")
    return int(text)


def _chosen(picked: Sequence[str], allowed: Sequence[str]) -> list[str]:
    if not set(picked) <= set(allowed):
        raise AppError("request_failed")
    return [value for value in allowed if value in picked]


def parse(values: Mapping[str, str], lists: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for lang in ("en", "hi"):
        result[f"name_{lang}"] = " ".join(values.get(f"name_{lang}", "").split())[:120]
        for part in ("help", "papers"):
            lines = (" ".join(x.split()) for x in values.get(f"{part}_{lang}", "").splitlines())
            result[f"{part}_{lang}"] = "\n".join(line for line in lines if line)[:600]
    if any(len(text) < 2 for text in result.values()):
        raise AppError("scheme_text_needed")
    result["source_url"] = values.get("source_url", "").strip()
    if not re.fullmatch(r"https://[^\s/]+\.[^\s]{2,480}", result["source_url"]):
        raise AppError("scheme_source_needed")
    low, high = _age(values.get("min_age", "")), _age(values.get("max_age", ""))
    if low is not None and high is not None and low > high:
        raise AppError("ages_invalid")
    wage = values.get("max_wage", "").strip()
    result |= {"min_age": low, "max_age": high, "max_wage": money(wage) if wage else None}
    if wage and result["max_wage"] is None:
        raise AppError("amount_invalid")
    for name, allowed in (
        ("home_states", HOME_STATES),
        ("work_states", STATES),
        ("skills", SKILLS),
        ("asks", tuple(ASKS)),
    ):
        result[name] = _chosen(lists.get(name, ()), allowed)
    return result


def _save(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("scheme_exists") from exc


def add(session: Session, actor: Actor, data: Mapping[str, Any]) -> Scheme:
    """`data` is from `parse`. Workers do not see it before the check."""
    actor.require("admin")
    scheme = Scheme(**data)
    session.add(scheme)
    _save(session)
    return scheme


def change(
    session: Session, actor: Actor, scheme_id: int, version: int, data: Mapping[str, Any]
) -> None:
    """Any change takes the scheme away from workers until it is checked again."""
    scheme = get(session, actor, scheme_id, lock=True)
    if scheme.version != version:
        raise Conflict("scheme_changed")
    new = {name: value for name, value in data.items() if getattr(scheme, name) != value}
    if new:
        for name, value in new.items():
            setattr(scheme, name, value)
        scheme.version += 1
        if scheme.status == "VERIFIED":
            scheme.status = "UNVERIFIED"
    _save(session)


def verify(
    session: Session, actor: Actor, scheme_id: int, version: int, confirmed: bool, now: datetime
) -> None:
    """The admin compared this version with the official page. Also used to check again."""
    scheme = get(session, actor, scheme_id, lock=True)
    if scheme.version != version:
        raise Conflict("scheme_changed")
    if not confirmed:
        raise AppError("scheme_confirm")
    scheme.status, scheme.checked_by, scheme.checked_at = "VERIFIED", actor.user_id, now
    session.commit()


def stop(session: Session, actor: Actor, scheme_id: int) -> None:
    """The scheme is over, or we do not want to show it. A new check shows it again."""
    get(session, actor, scheme_id, lock=True).status = "STOPPED"
    session.commit()
