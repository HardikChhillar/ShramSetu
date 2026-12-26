"""Insurance records and alerts before they end. No sales, no claims, no premiums from workers."""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import IST, ist_date
from app.core.errors import AppError, Conflict, NotFound
from app.core.i18n import translate
from app.core.permissions import Actor
from app.core.redact import LONG_NUMBER, remove_long_numbers
from app.integrations.sms import SmsSender
from app.modules.allocation import service as allocation
from app.modules.auth import accounts
from app.modules.industries import service as industries
from app.modules.insurance import repository
from app.modules.insurance.models import KINDS, InsurancePolicy
from app.modules.workers import service as workers
from app.modules.workers.rules import parse_date

PAGE = 50
FIRST_ALERT, LAST_ALERT = 30, 7  # days before the end
COVERS = ("COMPANY", "INDUSTRY", "WORKER")
LONGEST = timedelta(days=366 * 50)


@dataclass(frozen=True)
class PolicyView:
    policy: InsurancePolicy
    state: str  # ACTIVE, FUTURE, ENDING, ENDED, RENEWED or STOPPED
    industry: str | None
    worker: str | None
    worker_code: str | None
    renewed_by: int | None

    @property
    def covers(self) -> str:
        return "WORKER" if self.worker else "INDUSTRY" if self.industry else "COMPANY"


def _state(policy: InsurancePolicy, renewed: bool, today: date) -> str:
    if policy.stopped:
        return "STOPPED"
    if renewed:
        return "RENEWED"
    if policy.valid_to < today:
        return "ENDED"
    if policy.valid_to <= today + timedelta(days=FIRST_ALERT):
        return "ENDING"
    return "FUTURE" if policy.valid_from > today else "ACTIVE"


def _views(session: Session, found: Sequence[InsurancePolicy], today: date) -> list[PolicyView]:
    """For policies from a scoped query."""
    names = industries.names(session, {p.industry_id for p in found if p.industry_id})
    people = workers.get_many(session, [p.worker_id for p in found if p.worker_id])
    later = repository.renewed(session, [p.id for p in found])
    return [
        PolicyView(
            policy=p,
            state=_state(p, p.id in later, today),
            industry=names[p.industry_id] if p.industry_id else None,
            worker=people[p.worker_id].full_name if p.worker_id else None,
            worker_code=people[p.worker_id].code if p.worker_id else None,
            renewed_by=later.get(p.id),
        )
        for p in found
    ]


# --- reading


def search(
    session: Session, actor: Actor, ending: bool, text: str, page: int, now: datetime
) -> tuple[list[PolicyView], bool]:
    """One page of policies, and whether there are more."""
    actor.require("admin", "area_manager")
    today, text = ist_date(now), text.strip()
    people = [w.id for w in workers.by_codes(session, [text.upper()]).values()] if text else []
    until = today + timedelta(days=FIRST_ALERT) if ending else None
    found = repository.search(session, actor, until, text, people, (page - 1) * PAGE, PAGE + 1)
    return _views(session, found[:PAGE], today), len(found) > PAGE


def count_ending(session: Session, actor: Actor, now: datetime) -> int:
    """Ended or ending within 30 days, and neither renewed nor stopped."""
    until = ist_date(now) + timedelta(days=FIRST_ALERT)
    return repository.count_ending(session, actor, until)


def _get(session: Session, actor: Actor, policy_id: int, lock: bool = False) -> InsurancePolicy:
    actor.require("admin", "area_manager")
    found = repository.get(session, actor, policy_id, lock)
    if found is None:
        raise NotFound("policy_not_found")
    return found


def get(session: Session, actor: Actor, policy_id: int, now: datetime) -> PolicyView:
    return _views(session, [_get(session, actor, policy_id)], ist_date(now))[0]


def own_cover(session: Session, actor: Actor, now: datetime) -> list[PolicyView]:
    """What covers the worker who asks, today."""
    actor.require("worker")
    if actor.worker_id is None:
        return []
    today = ist_date(now)
    industry_id = allocation.works_at(session, actor.worker_id, today)
    found = repository.covering(session, actor.worker_id, industry_id, today)
    return _views(session, found, today)


# --- changing


def can_change(actor: Actor, policy: InsurancePolicy) -> bool:
    """A policy for everyone belongs to the admins; area managers may read it."""
    return actor.role == "admin" or policy.area_id is not None


def _changeable(session: Session, actor: Actor, policy_id: int) -> InsurancePolicy:
    policy = _get(session, actor, policy_id, lock=True)
    if not can_change(actor, policy):
        actor.require("admin")
    return policy


def _parse(values: Mapping[str, str]) -> dict[str, str | date]:
    kind = values.get("kind", "")
    insurer = remove_long_numbers(" ".join(values.get("insurer", "").split()))[:120]
    number = " ".join(values.get("number", "").split())
    phone = values.get("claim_phone", "").strip()
    start, end = parse_date(values.get("valid_from", "")), parse_date(values.get("valid_to", ""))
    if kind not in KINDS:
        raise AppError("policy_kind_needed")
    if len(insurer) < 2:
        raise AppError("insurer_needed")
    if LONG_NUMBER.search(number):
        raise AppError("policy_number_aadhaar")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./_-]{2,39}", number):
        raise AppError("policy_number_invalid")
    if phone and not re.fullmatch(r"\+?[0-9][0-9 -]{2,18}", phone):
        raise AppError("claim_phone_invalid")
    if start is None or end is None or not start <= end <= start + LONGEST:
        raise AppError("policy_dates_invalid")
    return {
        "kind": kind,
        "insurer": insurer,
        "number": number,
        "claim_phone": phone,
        "valid_from": start,
        "valid_to": end,
    }


def _covered(
    session: Session, actor: Actor, values: Mapping[str, str]
) -> tuple[int | None, int | None, int | None]:
    """Area, industry and worker of a new policy, within what this person may manage."""
    covers = values.get("covers", "")
    if covers == "COMPANY" and actor.role == "admin":
        return None, None, None
    if covers == "INDUSTRY":
        chosen = values.get("industry_id", "")
        for industry in industries.in_scope(session, actor):
            if str(industry.id) == chosen:
                return industry.area_id, industry.id, None
        raise AppError("policy_industry_needed")
    if covers == "WORKER":
        code = values.get("worker_code", "").strip().upper()
        worker = workers.by_codes(session, [code]).get(code)
        # The same answer for a wrong code and for someone in another area.
        if worker is None or not (actor.role == "admin" or worker.area_id in actor.area_ids):
            raise AppError("policy_worker_unknown")
        return worker.area_id, None, worker.id
    raise AppError("policy_covers_needed")


def _save(session: Session, code: str = "policy_exists") -> None:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict(code) from exc


def add(session: Session, actor: Actor, values: Mapping[str, str]) -> InsurancePolicy:
    actor.require("admin", "area_manager")
    area_id, industry_id, worker_id = _covered(session, actor, values)
    policy = InsurancePolicy(
        area_id=area_id, industry_id=industry_id, worker_id=worker_id, **_parse(values)
    )
    session.add(policy)
    _save(session)
    return policy


def change(session: Session, actor: Actor, policy_id: int, values: Mapping[str, str]) -> None:
    """Correct a mistake. Whom it covers stays; for that, stop it and add another."""
    policy, new = _changeable(session, actor, policy_id), _parse(values)
    if policy.stopped:
        raise Conflict("policy_moved_on")
    if new["valid_to"] != policy.valid_to:
        policy.alerted = None
    for name, value in new.items():
        if getattr(policy, name) != value:
            setattr(policy, name, value)
    _save(session)


def renew(
    session: Session, actor: Actor, policy_id: int, values: Mapping[str, str]
) -> InsurancePolicy:
    """The next period, for the same people. It ends the alerts about the old one."""
    old, new = _changeable(session, actor, policy_id), _parse(values)
    if old.stopped or repository.renewed(session, [old.id]):
        raise Conflict("policy_moved_on")
    end = new["valid_to"]
    if isinstance(end, date) and end <= old.valid_to:
        raise AppError("renewal_too_short")
    policy = InsurancePolicy(
        area_id=old.area_id,
        industry_id=old.industry_id,
        worker_id=old.worker_id,
        renews_id=old.id,
        **new,
    )
    session.add(policy)
    _save(session)
    return policy


def stop(session: Session, actor: Actor, policy_id: int) -> None:
    """Cancelled, or not needed any more. It covers nobody from now on and gives no alerts."""
    _changeable(session, actor, policy_id).stopped = True
    session.commit()


# --- alerts


def due_alerts(session: Session, now: datetime, limit: int = 500) -> list[tuple[int, int, int]]:
    """Marks what must be announced: 30 and 7 days before the end, once each, in the daytime.
    Returns (user, days, policies), so that each person gets one message and not one per policy."""
    if not 9 <= now.astimezone(IST).hour < 20:
        return []
    today = ist_date(now)
    last = today + timedelta(days=LAST_ALERT)
    first = today + timedelta(days=FIRST_ALERT)
    counts: Counter[tuple[int, int]] = Counter()
    staff: dict[int | None, list[int]] = {}
    while found := repository.lock_to_alert(session, today, first, last, limit):
        for policy in found:
            policy.alerted = LAST_ALERT if policy.valid_to <= last else FIRST_ALERT
            if policy.area_id not in staff:
                staff[policy.area_id] = list(accounts.staff(session, policy.area_id))
            for user_id in staff[policy.area_id]:
                counts[user_id, policy.alerted] += 1
        session.commit()
    return [(user_id, days, count) for (user_id, days), count in sorted(counts.items())]


def notify(session: Session, user_id: int, days: int, count: int, sms: SmsSender) -> None:
    """How many, and nothing about whom or what."""
    for phone in accounts.phones(session, [user_id]).values():
        sms.send(phone, f"{translate('en', f'sms.INSURANCE_{days}')} {count}")
