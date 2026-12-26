"""Key numbers for each role. Every number comes from the service that owns it, which limits it to
what the person may see; nothing is counted here that they could not open."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import NotFound
from app.core.permissions import Actor
from app.modules.allocation import service as allocation
from app.modules.attendance import register
from app.modules.auth import accounts
from app.modules.billing import service as billing
from app.modules.demand import service as demand
from app.modules.housing import service as housing
from app.modules.industries import service as industries
from app.modules.payroll import service as payroll
from app.modules.tickets import service as tickets
from app.modules.workers import service as workers

DAYS = 14
MONTHS = 6
PAGE = 50
SORTS = ("places", "attendance", "late", "people")


@dataclass(frozen=True)
class Figure:
    key: str
    value: int | Decimal | None  # None: nothing to count yet
    unit: Literal["", "%", "INR"] = ""
    of: int | None = None  # "3 of 12"
    sources: tuple[int, int] | None = None  # industries in the number, and industries with people
    alarm: bool = False
    url: str = ""


@dataclass(frozen=True)
class DayRate:
    day: date
    due: int
    worked: Decimal
    percent: Decimal | None


@dataclass(frozen=True)
class Row:
    """One area or one industry."""

    id: int
    name: str
    people: int
    places: int
    percent: Decimal | None
    late: int


@dataclass(frozen=True)
class MonthRow:
    month: date
    people: int
    gross: Decimal
    net: Decimal
    invoices: int
    invoiced: Decimal  # before GST
    own: Decimal  # our margin and fee in it


@dataclass(frozen=True)
class Overview:
    figures: list[Figure]
    days: list[DayRate] = field(default_factory=list)
    areas: list[Row] = field(default_factory=list)
    industries: list[Row] = field(default_factory=list)
    months: list[MonthRow] = field(default_factory=list)


def percent(worked: Decimal, due: int) -> Decimal | None:
    """Rounded down, so that 100 means everyone."""
    return (worked * 1000 // due) / 10 if due else None


# --- operations: admin, area manager, HR


@dataclass
class _Sums:
    people: int = 0
    places: int = 0
    due: int = 0
    worked: Decimal = Decimal(0)
    late: int = 0

    def row(self, key: int, name: str) -> Row:
        rate = percent(self.worked, self.due)
        return Row(key, name, self.people, self.places, rate, self.late)


def _add(parts: Iterable[_Sums]) -> _Sums:
    total = _Sums()
    for part in parts:
        total.people += part.people
        total.places += part.places
        total.due += part.due
        total.worked += part.worked
        total.late += part.late
    return total


def _operations(session: Session, actor: Actor, area_id: int | None, now: datetime) -> Overview:
    today = ist_date(now)
    known = {
        i.id: i
        for i in industries.in_scope(session, actor)
        if area_id is None or i.area_id == area_id
    }
    sums = {key: _Sums() for key in known}
    for key, people in allocation.at_work(session, actor, today).items():
        if key in sums:
            sums[key].people = people
    for key, places in demand.open_places(session, actor).items():
        if key in sums:
            sums[key].places = places
    first = today - timedelta(days=DAYS)
    rates = {first + timedelta(days=n): _Sums() for n in range(DAYS)}
    for key, day, due, worked in register.daily(session, actor, first, today - timedelta(days=1)):
        if key in sums:
            for part in (sums[key], rates[day]):
                part.due += due
                part.worked += worked
    by_area: dict[int, list[_Sums]] = {}
    for key, part in sums.items():
        by_area.setdefault(known[key].area_id, []).append(part)
    unfinished = 0
    for area, industry_id, count, late in tickets.unfinished(session, actor, now):
        if area_id is not None and area != area_id:
            continue
        unfinished += count
        # A problem at a room, or of someone without a job, counts for the area only.
        by_area.setdefault(area, []).append(_Sums(late=late))
        if industry_id in sums:
            sums[industry_id].late += late
            by_area[area][-1].late = 0
    total = _add(part for parts in by_area.values() for part in parts)
    where = f"?area={area_id}" if area_id is not None else ""
    figures = [
        Figure("at_work", total.people, url="/assignments"),
        Figure("places", total.places, alarm=total.places > 0, url="/demands"),
        Figure(
            "attendance",
            percent(total.worked, total.due),
            "%",
            sources=None
            if actor.role == "hr"
            else (
                sum(1 for part in sums.values() if part.due),
                sum(1 for part in sums.values() if part.due or part.people),
            ),
            url=f"/overview{where}#days",
        ),
        Figure("late", total.late, of=unfinished, alarm=total.late > 0, url="/tickets"),
    ]
    names = accounts.area_names(session)
    shown = [
        part.row(key, known[key].name)
        for key, part in sums.items()
        if part.people or part.places or part.due or part.late
    ]
    return Overview(
        figures,
        [
            DayRate(day, part.due, part.worked, percent(part.worked, part.due))
            for day, part in reversed(rates.items())
        ],
        sorted((_add(parts).row(a, names[a]) for a, parts in by_area.items()), key=lambda r: r.name)
        if actor.role != "hr"
        else [],
        shown if actor.role != "hr" else [],
    )


def _supply(
    session: Session, actor: Actor, area_id: int | None, placed: int, now: datetime
) -> list[Figure]:
    """Workers without a job, and free beds."""

    def here[T](found: Mapping[int, T]) -> list[T]:
        return [value for area, value in found.items() if area_id in (None, area)]

    verified = sum(here(workers.count_verified(session, actor)))
    beds = here(housing.beds_by_area(session, actor, now))
    free, every = sum(free for _, free in beds), sum(n for n, _ in beds)
    return [
        Figure("no_job", max(verified - placed, 0), of=verified, url="/workers"),
        Figure("beds", free, of=every, url="/properties"),
    ]


# --- money: admin, payroll


def _money(
    session: Session, actor: Actor, area_id: int | None, today: date
) -> tuple[list[Figure], list[MonthRow]]:
    month = payroll.last_month(today)
    since = month
    for _ in range(MONTHS - 1):
        since = payroll.last_month(since)
    paid = payroll.by_month(session, actor, since, area_id)
    billed = billing.by_month(session, actor, since, area_id)
    end = today.replace(day=1) - timedelta(days=1)
    working = allocation.industries_with_work(session, month, end)
    expected = sum(1 for area in working.values() if area_id in (None, area))
    locked = payroll.progress(session, actor, month, area_id).get("APPROVED", 0)
    rows = []
    for key in sorted({*paid, *billed}, reverse=True):
        people, gross, net = paid.get(key, (0, Decimal(0), Decimal(0)))
        count, value, own = billed.get(key, (0, Decimal(0), Decimal(0)))
        rows.append(MonthRow(key, people, gross, net, count, value, own))
    last = next((row for row in rows if row.month == month), None)
    link, bills = f"/payroll?month={month:%Y-%m}", f"/billing?month={month:%Y-%m}"
    return [
        Figure("runs", locked, of=max(expected, locked), alarm=locked < expected, url=link),
        Figure("net", last.net if last else None, "INR", url=link),
        Figure("invoices", last.invoices if last else 0, of=locked, url=bills,
               alarm=(last.invoices if last else 0) < locked),
        Figure("own", last.own if last else None, "INR", url=bills),
    ], rows  # fmt: skip


# --- owner and worker


def _owner(session: Session, actor: Actor, now: datetime) -> list[Figure]:
    beds = housing.beds_by_area(session, actor, now).values()
    staying, leaving, rent = housing.residents(session, actor, now)
    return [
        Figure("beds", sum(free for _, free in beds), of=sum(n for n, _ in beds),
               url="/properties"),
        Figure("staying", staying, url="/stays?group=staying"),
        Figure("leaving", leaving, url="/stays?group=staying"),
        Figure("rent", rent, "INR", url="/stays?group=staying"),
    ]  # fmt: skip


def _worker(session: Session, actor: Actor, now: datetime) -> list[Figure]:
    slips = payroll.own_slips(session, actor)
    month = register.own_month(session, actor, ist_date(now), now)
    return [
        Figure("my_days", month.worked, url="/my-days"),
        Figure("my_pay", slips[0][0].net if slips else None, "INR", url="/my-pay"),
    ]


# --- what the pages ask for


def first_page(session: Session, actor: Actor, now: datetime) -> Overview:
    """At most four numbers, and the last 14 days for those who look after attendance."""
    if actor.role == "owner":
        return Overview(_owner(session, actor, now))
    if actor.role == "worker":
        return Overview(_worker(session, actor, now) if actor.worker_id is not None else [])
    if actor.role == "payroll":
        return Overview(_money(session, actor, None, ist_date(now))[0])
    return _operations(session, actor, None, now)


def headline(session: Session, actor: Actor, now: datetime) -> list[Figure]:
    return first_page(session, actor, now).figures


def areas(session: Session, actor: Actor) -> dict[int, str]:
    """Areas to choose from."""
    if actor.role not in ("admin", "payroll", "area_manager"):
        return {}
    names = accounts.area_names(session)
    if actor.role == "area_manager":
        return {key: name for key, name in names.items() if key in actor.area_ids}
    return names


def _order(row: Row, sort: str) -> tuple[bool, Decimal | int, str]:
    """Those that need attention first."""
    if sort == "attendance":
        return row.percent is None, row.percent or 0, row.name
    return False, -int(getattr(row, sort)), row.name


def overview(
    session: Session, actor: Actor, area_id: int | None, sort: str, now: datetime
) -> Overview:
    """Everything on one page, for one area or for all that the person may see."""
    actor.require("admin", "area_manager", "hr", "payroll")
    if area_id is not None and area_id not in areas(session, actor):
        raise NotFound("area_not_found")
    if actor.role == "payroll":
        figures, months = _money(session, actor, area_id, ist_date(now))
        return Overview(figures, months=months)
    found = _operations(session, actor, area_id, now)
    if actor.role == "hr":
        return found
    placed = sum(row.people for row in found.industries)
    found.figures.extend(_supply(session, actor, area_id, placed, now))
    found.industries.sort(key=lambda row: _order(row, sort if sort in SORTS else SORTS[0]))
    if actor.role == "admin":
        figures, months = _money(session, actor, area_id, ist_date(now))
        found.figures.extend(figures)
        found.months.extend(months)
    return found
