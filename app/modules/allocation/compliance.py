"""Minimum wages, EPF/ESIC ceilings, licences and the alerts about them."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.modules.allocation import repository
from app.modules.allocation.models import (
    LIMIT_KINDS,
    RATE_KINDS,
    TAX_KINDS,
    WAGE_CLASSES,
    Assignment,
    ContributionRate,
    Licence,
    MinimumWage,
    StatutoryLimit,
)
from app.modules.auth import accounts
from app.modules.auth.admin import STATES
from app.modules.industries import service as industries
from app.modules.workers import service as workers

EXPIRY_NOTICE = timedelta(days=60)
NEAR_LIMIT = Decimal("0.9")


def money(text: str) -> Decimal | None:
    """Rupees as typed, with or without commas; None if it is not an amount."""
    text = text.replace(",", "").replace("₹", "").strip()
    if not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,2})?", text):
        return None
    return Decimal(text) or None


# --- the wage check


class WageRules:
    """Compares wages with the minimum for a state, class and date. Remembers what it looked up,
    so one instance serves a whole import."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.states = accounts.area_states(session)
        self.rows: dict[tuple[int, str, date], MinimumWage | None] = {}
        self.known: dict[tuple[str, str], list[MinimumWage]] = {}
        for row in repository.minimum_wages(session):  # newest first within a state and class
            self.known.setdefault((row.state, row.wage_class), []).append(row)

    def minimum(self, area_id: int, wage_class: str, day: date) -> MinimumWage | None:
        key = (area_id, wage_class, day)
        if key not in self.rows:
            rows = self.known.get((self.states[area_id], wage_class), [])
            self.rows[key] = next((row for row in rows if row.effective_from <= day), None)
        return self.rows[key]

    def minimums_on(self, day: date) -> dict[tuple[int, str], Decimal]:
        """By area and wage class."""
        return {
            (area_id, wage_class): row.monthly
            for area_id in self.states
            for wage_class in WAGE_CLASSES
            if (row := self.minimum(area_id, wage_class, day)) is not None
        }

    def at_least(self, area_id: int, wage_class: str, monthly: Decimal, day: date) -> Decimal:
        """The wage to pay for a day: never below the minimum, even if a raise came too late."""
        row = self.minimum(area_id, wage_class, day)
        if row is None or (row.verified_at is None and get_settings().app_env == "production"):
            return monthly
        return max(monthly, row.monthly)

    def problem(self, area_id: int, wage_class: str, monthly: Decimal, day: date) -> str | None:
        """An error code, or None when a worker may be assigned at this wage."""
        row = self.minimum(area_id, wage_class, day)
        if row is None:
            return "wage_row_missing"
        if monthly < row.monthly:
            return "wage_below_minimum"
        if row.verified_at is None and get_settings().app_env == "production":
            return "wage_unverified"
        return None

    def check(self, area_id: int, wage_class: str, monthly: Decimal, day: date) -> MinimumWage:
        problem = self.problem(area_id, wage_class, monthly, day)
        row = self.minimum(area_id, wage_class, day)
        if problem or row is None:
            raise Conflict(problem or "wage_row_missing")
        return row


def limits_on(session: Session, day: date) -> dict[str, StatutoryLimit]:
    found: dict[str, StatutoryLimit] = {}
    for row in repository.limits(session):  # newest first within a kind
        if row.effective_from <= day:
            found.setdefault(row.kind, row)
    return found


def rates_on(session: Session, day: date) -> dict[str, ContributionRate]:
    found: dict[str, ContributionRate] = {}
    for row in repository.rates(session):  # newest first within a kind
        if row.effective_from <= day:
            found.setdefault(row.kind, row)
    return found


def cover(session: Session, monthly: Decimal, day: date) -> dict[str, str]:
    """EPF and ESIC: APPLIES up to the ceiling, ABOVE it, or UNKNOWN without a ceiling. Someone
    above it may still be a member from before, so ABOVE is not a "no"."""
    found = limits_on(session, day)
    return {
        kind: "UNKNOWN"
        if kind not in found
        else "APPLIES"
        if monthly <= found[kind].monthly
        else "ABOVE"
        for kind in ("EPF", "ESIC")
    }


def is_migrant(
    session: Session, area_id: int, home_state: str, monthly: Decimal, day: date
) -> bool:
    """Inter-state migrant worker: from another state, with a wage within the limit."""
    limit = limits_on(session, day).get("MIGRANT")
    away = home_state != accounts.area_states(session)[area_id]
    return away and limit is not None and monthly <= limit.monthly


# --- admins keep the figures


def figures(
    session: Session, actor: Actor
) -> tuple[Sequence[MinimumWage], Sequence[StatutoryLimit], Sequence[ContributionRate]]:
    actor.require("admin")
    return repository.minimum_wages(session), repository.limits(session), repository.rates(session)


def add_figure(
    session: Session,
    actor: Actor,
    kind: str,
    state: str,
    monthly: Decimal | None,
    effective_from: date | None,
    source_url: str,
) -> None:
    """A minimum wage (`kind` is a wage class, with a state), a ceiling, or a contribution rate, for
    which `monthly` is the percentage. Starts UNVERIFIED."""
    actor.require("admin")
    source_url = source_url.strip()
    if monthly is None:
        raise AppError("amount_invalid")
    if effective_from is None:
        raise AppError("date_needed")
    if not re.fullmatch(r"https?://\S{4,480}", source_url):
        raise AppError("source_needed")
    if kind in WAGE_CLASSES and state in STATES:
        session.add(
            MinimumWage(
                state=state,
                wage_class=kind,
                monthly=monthly,
                effective_from=effective_from,
                source_url=source_url,
            )
        )
    elif kind in LIMIT_KINDS:
        session.add(
            StatutoryLimit(
                kind=kind, monthly=monthly, effective_from=effective_from, source_url=source_url
            )
        )
    elif kind in RATE_KINDS + TAX_KINDS:
        if monthly > 25:
            raise AppError("amount_invalid")
        session.add(
            ContributionRate(
                kind=kind, percent=monthly, effective_from=effective_from, source_url=source_url
            )
        )
    else:
        raise AppError("request_failed")
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("figure_exists") from exc


type Figure = MinimumWage | StatutoryLimit | ContributionRate


def _figure(session: Session, table: str, row_id: int) -> Figure:
    row: Figure | None = None
    if table == "wage":
        row = session.get(MinimumWage, row_id, with_for_update=True)
    elif table == "limit":
        row = session.get(StatutoryLimit, row_id, with_for_update=True)
    elif table == "rate":
        row = session.get(ContributionRate, row_id, with_for_update=True)
    if row is None:
        raise NotFound("page_not_found")
    return row


def verify_figure(session: Session, actor: Actor, table: str, row_id: int, now: datetime) -> None:
    """The admin has compared it with the official notification. It can no longer be removed."""
    actor.require("admin")
    row = _figure(session, table, row_id)
    if row.verified_at is None:
        row.verified_by, row.verified_at = actor.user_id, now
        session.commit()


def remove_figure(session: Session, actor: Actor, table: str, row_id: int) -> None:
    actor.require("admin")
    row = _figure(session, table, row_id)
    if row.verified_at is not None:
        raise Conflict("figure_in_use")
    session.delete(row)
    try:
        session.commit()
    except IntegrityError as exc:  # a wage was already checked against it
        session.rollback()
        raise Conflict("figure_in_use") from exc


# --- licences and alerts


def add_licence(
    session: Session,
    actor: Actor,
    state: str,
    number: str,
    worker_limit: int,
    valid_from: date | None,
    valid_to: date | None,
) -> None:
    actor.require("admin")
    number = " ".join(number.split())[:80]
    if state not in STATES or not number or not 1 <= worker_limit <= 1_000_000:
        raise AppError("licence_invalid")
    if valid_from is None or valid_to is None or valid_to < valid_from:
        raise AppError("licence_invalid")
    session.add(
        Licence(
            state=state,
            number=number,
            worker_limit=worker_limit,
            valid_from=valid_from,
            valid_to=valid_to,
        )
    )
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("licence_exists") from exc


def retire_licence(session: Session, actor: Actor, licence_id: int) -> None:
    actor.require("admin")
    licence = session.get(Licence, licence_id, with_for_update=True)
    if licence is None:
        raise NotFound("page_not_found")
    licence.retired = True
    session.commit()


@dataclass(frozen=True)
class Alert:
    code: str
    serious: bool
    detail: str


@dataclass
class Overview:
    alerts: list[Alert] = field(default_factory=list)
    states: list[tuple[str, int, int, int]] = field(default_factory=list)
    industries: list[tuple[str, int, int]] = field(default_factory=list)
    licences: Sequence[Licence] = ()
    underpaid: Sequence[Assignment] = ()


def _licence_alerts(
    licences: Sequence[Licence], deployed: Counter[str], today: date
) -> list[Alert]:
    alerts = []
    current = [lic for lic in licences if not lic.retired]
    for lic in current:
        detail = f"{lic.state}, {lic.number}: {lic.valid_to:%d/%m/%Y}"
        if lic.valid_to < today:
            alerts.append(Alert("LICENCE_EXPIRED", True, detail))
        elif lic.valid_to <= today + EXPIRY_NOTICE:
            alerts.append(Alert("LICENCE_EXPIRING", False, detail))
    for state, count in sorted(deployed.items()):
        valid = [
            lic for lic in current if lic.state == state and lic.valid_from <= today <= lic.valid_to
        ]
        allowed = sum(lic.worker_limit for lic in valid)
        detail = f"{state}: {count:,} / {allowed:,}"
        if not valid:
            alerts.append(Alert("LICENCE_NONE", True, f"{state}: {count:,}"))
        elif count > allowed:
            alerts.append(Alert("LICENCE_OVER", True, detail))
        elif count >= allowed * NEAR_LIMIT:
            alerts.append(Alert("LICENCE_NEAR", False, detail))
    return alerts


def overview(session: Session, actor: Actor, today: date) -> Overview:
    actor.require("admin")
    states = accounts.area_states(session)
    names = industries.names(session)
    rules = WageRules(session)
    limit = limits_on(session, today).get("MIGRANT")
    rows = repository.headcount(
        session, workers.directory(), states, limit.monthly if limit else None, today
    )
    deployed: Counter[str] = Counter()
    migrants: Counter[str] = Counter()
    for area_id, _, total, away in rows:
        deployed[states[area_id]] += total
        migrants[states[area_id]] += away
    result = Overview(licences=repository.licences(session))
    result.alerts = _licence_alerts(result.licences, deployed, today)
    allowed = Counter[str]()
    for lic in result.licences:
        if not lic.retired and lic.valid_from <= today <= lic.valid_to:
            allowed[lic.state] += lic.worker_limit
    result.states = [(s, n, migrants[s], allowed[s]) for s, n in sorted(deployed.items())]
    result.industries = sorted(
        ((names[industry], total, away) for _, industry, total, away in rows),
        key=lambda row: (-row[1], row[0]),
    )
    minimum = rules.minimums_on(today)
    count, result.underpaid = repository.below_minimum(session, minimum, today, 50)
    if count:
        result.alerts.insert(0, Alert("BELOW_MINIMUM", True, f"{count:,}"))
    used = {row.id: row for row in rules.rows.values() if row is not None}
    unverified = sum(row.verified_at is None for row in used.values())
    if unverified:
        result.alerts.append(Alert("UNVERIFIED", False, str(unverified)))
    return result
