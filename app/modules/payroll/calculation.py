"""Pure wage arithmetic, without a database. The same input always gives the same payslip.

- A day is worth monthly wage / 26. A weekly off is not counted: the 26 allow for it.
- Someone who worked the whole month without a missed day gets at least the full monthly wage, so
  that a short month (February) cannot push anyone below the monthly minimum.
- An overtime hour is worth twice an hour of an eight-hour day (Code on Wages s.14).
- EPF and ESIC are taken on wages without overtime. If overtime is more than half of everything,
  the part above half counts as wages too (Code on Wages s.2(y)).
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

ZERO = Decimal(0)
MONTH_DAYS = 26
DAY_HOURS = 8
VALUE = {
    "PRESENT": Decimal(1),
    "HALF_DAY": Decimal("0.5"),
    "PAID_LEAVE": Decimal(1),
    "HOLIDAY": Decimal(1),
}
FULL = ("PRESENT", "PAID_LEAVE", "HOLIDAY", "WEEKLY_OFF")


def paise(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def rupee(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1), ROUND_HALF_UP)


def rupee_up(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1), ROUND_CEILING)


def last_day(month: date) -> date:
    return (month + timedelta(days=31)).replace(day=1) - timedelta(days=1)


def month_days(month: date) -> list[date]:
    return [month + timedelta(days=n) for n in range(last_day(month).day)]


@dataclass(frozen=True)
class Entry:
    day: date
    status: str
    overtime: Decimal
    wage: Decimal  # monthly wage in force that day


@dataclass(frozen=True)
class Earned:
    marks: Counter[str] = field(default_factory=Counter)
    paid_days: Decimal = ZERO
    hours: Decimal = ZERO
    basic: Decimal = ZERO
    overtime: Decimal = ZERO


def earn(month: date, entries: Sequence[Entry], employed: Callable[[date], bool]) -> Earned:
    worth = sum((VALUE.get(e.status, ZERO) * e.wage for e in entries), ZERO)
    hours = sum((e.overtime * e.wage for e in entries), ZERO)
    basic = worth / MONTH_DAYS
    full = {e.day: e.wage for e in entries if e.status in FULL}
    days = month_days(month)
    if all(day in full and employed(day) for day in days):
        basic = max(basic, sum(full.values(), ZERO) / len(days))
    return Earned(
        marks=Counter(e.status for e in entries),
        paid_days=sum((VALUE.get(e.status, ZERO) for e in entries), ZERO),
        hours=sum((e.overtime for e in entries), ZERO),
        basic=paise(basic),
        overtime=paise(hours * 2 / (MONTH_DAYS * DAY_HOURS)),
    )


@dataclass(frozen=True)
class Rates:
    """Percentages, and the EPF ceiling. EPF or ESIC is None for someone who is not covered."""

    percent: Mapping[str, Decimal]
    epf_ceiling: Decimal

    def of(self, kind: str, wages: Decimal) -> Decimal:
        return wages * self.percent[kind] / 100


@dataclass(frozen=True)
class Change:
    """What an earlier month should have paid, less what was paid."""

    month: date
    basic: Decimal
    overtime: Decimal


@dataclass(frozen=True)
class Pay:
    basic: Decimal
    overtime_pay: Decimal
    arrears: Decimal
    gross: Decimal
    epf: Decimal
    esic: Decimal
    recovered: Decimal
    other: Decimal
    net: Decimal
    employer_epf: Decimal
    employer_esic: Decimal
    changes: tuple[Change, ...]


def _take(owed: Decimal, room: Decimal) -> Decimal:
    """A change as it can be made now: additions in full, recoveries only while there is room."""
    return owed if owed >= 0 else -min(-owed, room)


def pay(
    earned: Earned,
    owed: Sequence[Change],
    other: Decimal,
    rates: Rates,
    has_epf: bool,
    has_esic: bool,
) -> Pay:
    """One payslip. All deductions together stay within half of the gross (s.18); what does not fit
    is recovered in later months. `other` is cut to what fits, which the caller must report."""

    def statutory(basic: Decimal, overtime: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        basic, overtime = max(basic, ZERO), max(overtime, ZERO)
        wages = max(basic, (basic + overtime) / 2)
        capped = min(wages, rates.epf_ceiling)
        return (
            rupee(rates.of("EPF_WORKER", capped)) if has_epf else ZERO,
            # Rounding up a few rupees of back pay could take more than half of it.
            rupee_up(rates.of("ESIC_WORKER", wages)) if has_esic and wages >= 10 else ZERO,
            rupee(rates.of("EPF_EMPLOYER", capped)) + rupee(rates.of("EPF_CHARGES", capped))
            if has_epf
            else ZERO,
            rupee_up(rates.of("ESIC_EMPLOYER", wages)) if has_esic else ZERO,
        )

    more_basic = sum((c.basic for c in owed if c.basic > 0), ZERO)
    more_overtime = sum((c.overtime for c in owed if c.overtime > 0), ZERO)
    basic, overtime = earned.basic + more_basic, earned.overtime + more_overtime
    gross = basic + overtime
    epf, esic, *_ = statutory(basic, overtime)
    room = max(gross / 2 - epf - esic, ZERO)
    room = room.quantize(Decimal("0.01"), "ROUND_FLOOR")
    other = min(other, room)
    room -= other
    changes, recovered = [], ZERO
    for change in sorted(owed, key=lambda c: c.month):
        now_basic = _take(change.basic, room)
        room += min(now_basic, ZERO)
        now_overtime = _take(change.overtime, room)
        room += min(now_overtime, ZERO)
        recovered -= min(now_basic, ZERO) + min(now_overtime, ZERO)
        basic += min(now_basic, ZERO)
        overtime += min(now_overtime, ZERO)
        if now_basic or now_overtime:
            changes.append(Change(change.month, now_basic, now_overtime))
    # Contributions were already paid on what is taken back now.
    epf, esic, employer_epf, employer_esic = statutory(basic, overtime)
    return Pay(
        basic=earned.basic,
        overtime_pay=earned.overtime,
        arrears=more_basic + more_overtime,
        gross=gross,
        epf=epf,
        esic=esic,
        recovered=recovered,
        other=other,
        net=gross - epf - esic - recovered - other,
        employer_epf=employer_epf,
        employer_esic=employer_esic,
        changes=tuple(changes),
    )
