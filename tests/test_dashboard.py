from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.core.clock import ist_date, utcnow
from app.core.errors import AppError
from app.core.i18n import translate
from app.core.permissions import Actor
from app.modules.allocation.models import Assignment
from app.modules.attendance import register
from app.modules.attendance.models import Attendance, AttendanceSheet
from app.modules.auth.models import Area
from app.modules.billing.models import Invoice
from app.modules.dashboard import service
from app.modules.dashboard.service import Figure, Overview
from app.modules.demand.models import Demand, DemandLine
from app.modules.industries.models import Industry
from app.modules.payroll.models import Payslip, WageRun
from app.modules.payroll.service import last_month
from app.modules.tickets.models import UNFINISHED, Ticket
from app.modules.workers.models import Worker
from app.web.render import count, short
from tests.helpers import login
from tests.test_attendance import actor, refused, user

D = Decimal
NOW = utcnow()
TODAY = ist_date(NOW)
FIRST = TODAY - timedelta(days=service.DAYS)


def see(session: Session, role: str, area: int | None = None, sort: str = "") -> Overview:
    return service.overview(session, actor(session, role), area, sort, NOW)


def figure(found: Overview | list[Figure], key: str) -> Figure:
    figures = found.figures if isinstance(found, Overview) else found
    return next(f for f in figures if f.key == key)


def raw_attendance(session: Session, industry_id: int | None = None) -> tuple[int, Decimal]:
    """Counted again from every single mark."""
    query = (
        select(Attendance.status, func.count())
        .join(AttendanceSheet, AttendanceSheet.id == Attendance.sheet_id)
        .where(AttendanceSheet.status == "APPROVED", Attendance.work_date.between(FIRST, TODAY))
        .group_by(Attendance.status)
    )
    if industry_id:
        query = query.where(AttendanceSheet.industry_id == industry_id)
    marks = {status: people for status, people in session.execute(query)}
    half = marks.get("HALF_DAY", 0)
    worked = marks.get("PRESENT", 0) + D(half) / 2
    return marks.get("PRESENT", 0) + half + marks.get("ABSENT", 0), worked


def second_area(session: Session) -> tuple[int, int]:
    """Moves one industry with its records to a new area. Returns the area and the industry."""
    area = Area(code="FAR", name="Far", state="Haryana")
    session.add(area)
    session.flush()
    mine = user(session, "hr").industry_id
    industry = session.scalars(
        select(Assignment.industry_id).where(Assignment.industry_id != mine).limit(1)
    ).one()
    session.execute(update(Industry).where(Industry.id == industry).values(area_id=area.id))
    for model in (Assignment, Demand, AttendanceSheet, Ticket, WageRun, Invoice):
        session.execute(update(model).where(model.industry_id == industry).values(area_id=area.id))
    session.commit()
    return area.id, industry


# --- the numbers are right


def test_numbers_match_the_records(small: Session) -> None:
    found = see(small, "admin")
    working = small.scalar(
        select(func.count()).where(
            ~Assignment.cancelled,
            Assignment.start_date <= TODAY,
            func.coalesce(Assignment.end_date, TODAY) >= TODAY,
        )
    )
    assert figure(found, "at_work").value == working and working
    places = small.scalar(
        select(func.sum(DemandLine.quantity - DemandLine.filled))
        .join(Demand)
        .where(Demand.status.in_(("ACCEPTED", "PARTLY_FILLED")))
    )
    assert figure(found, "places").value == places and places
    due, worked = raw_attendance(small)
    assert due and sum(d.due for d in found.days) == due
    assert sum(d.worked for d in found.days) == worked
    assert figure(found, "attendance").value == service.percent(worked, due)
    assert figure(found, "attendance").sources == (1, 12)  # only one industry has any yet
    late = select(func.count(Ticket.id)).where(Ticket.status.in_(UNFINISHED))
    assert figure(found, "late").of == small.scalar(late)
    assert figure(found, "late").value == small.scalar(late.where(Ticket.due_at <= NOW))
    verified = small.scalar(select(func.count(Worker.id)).where(Worker.status == "VERIFIED"))
    assert figure(found, "no_job").of == verified
    beds = figure(found, "beds")  # 5 people hold a bed or will; the waiting property is left out
    assert (beds.value, beds.of) == (12, 16)
    # The parts add up to the whole.
    assert sum(r.people for r in found.industries) == working
    assert sum(r.places for r in found.industries) == places
    assert [r.people for r in found.areas] == [working]


def test_totals_follow_approval_and_correction(small: Session) -> None:
    manager = actor(small, "area_manager")
    sheet = small.scalars(select(AttendanceSheet).where(AttendanceSheet.status == "SUBMITTED"))
    waiting = sheet.first()
    assert waiting is not None and waiting.people_due == 0
    before = raw_attendance(small)[0]
    register.approve(small, manager, {waiting.id: waiting.version}, NOW)
    small.refresh(waiting)
    assert waiting.people_due > 0
    assert raw_attendance(small)[0] == before + waiting.people_due
    row = small.scalars(
        select(Attendance).where(Attendance.sheet_id == waiting.id, Attendance.status == "PRESENT")
    ).first()
    assert row is not None
    worked = waiting.people_worked
    steps = (("HALF_DAY", D("0.5")), ("ABSENT", D(1)), ("PAID_LEAVE", D(1)))
    for n, (status, change) in enumerate(steps):
        at = NOW + timedelta(minutes=n)
        value = register.Mark(status)
        register.correct(small, manager, row.worker_id, row.work_date, value, None, "Wrong", at)
        small.refresh(waiting)
        assert waiting.people_worked == worked - change, status
    found = see(small, "admin")
    due, all_worked = raw_attendance(small)
    assert (sum(d.due for d in found.days), sum(d.worked for d in found.days)) == (due, all_worked)


def test_money_counts_locked_runs_and_valid_invoices(small: Session) -> None:
    month, run_by = last_month(TODAY), user(small, "payroll").id
    industries = small.scalars(select(Industry).order_by(Industry.id).limit(3)).all()
    people = small.scalars(select(Worker.id).order_by(Worker.id).limit(3)).all()
    small.execute(text("TRUNCATE wage_run CASCADE"))
    zero = {c.name: 0 for c in Payslip.__table__.columns}
    runs = []
    for industry in industries:
        run = WageRun(area_id=industry.area_id, industry_id=industry.id, month=month,
                      created_by=run_by, blocked=False)  # fmt: skip
        small.add(run)
        small.flush()
        ids = {"run_id": run.id, "area_id": run.area_id, "monthly": 9000}
        small.add_all(
            Payslip(**{**zero, **ids, "worker_id": w, "gross": 1000, "basic": 1000, "net": 900,
                       "epf": 100, "paid_days": 3, "present": 3})
            for w in people
        )  # fmt: skip
        runs.append(run)
    small.flush()
    for run in runs[:2]:
        run.status, run.submitted_by, run.approved_by = "SUBMITTED", run_by, None
        run.submitted_at = NOW
        small.flush()
        run.status, run.approved_by = "APPROVED", user(small, "admin").id
        run.approved_at = NOW
    small.commit()
    found = see(small, "payroll")
    assert not found.days and not found.industries and not found.areas
    runs_done = figure(found, "runs")
    assert runs_done.value == 2 and runs_done.of and runs_done.of > 2 and runs_done.alarm
    assert figure(found, "net").value == 5400
    assert (figure(found, "invoices").value, figure(found, "invoices").of) == (0, 2)
    [row] = found.months
    assert (row.month, row.people, row.gross, row.net) == (month, 6, D(6000), D(5400))
    assert figure(see(small, "admin"), "net").value == 5400


def test_rounding_and_large_amounts() -> None:
    assert service.percent(D(999), 1000) == D("99.9")
    assert service.percent(D("1999.5"), 2000) == D("99.9")  # never 100 when someone was missing
    assert service.percent(D(5), 5) == 100 and service.percent(D(0), 0) is None

    def t(key: str) -> str:
        return translate("en", key)

    assert short(D("1575000000"), t) == "₹157.50 crore"
    assert short(D("9999999.99"), t) == "₹99.99 lakh"
    assert short(D("99999.99"), t) == "₹99,999"
    assert (count(107000), count(D("18.5")), count(D("18.0"))) == ("1,07,000", "18.5", "18")


# --- nobody gets a number from outside


def test_area_manager_never_counts_another_area(small: Session) -> None:
    whole = see(small, "admin")
    area, industry = second_area(small)
    mine, far = see(small, "area_manager"), see(small, "admin", area)
    assert industry not in {r.id for r in mine.industries}
    assert [r.id for r in far.industries] == [industry]
    assert not mine.areas or area not in {r.id for r in mine.areas}
    for key in ("at_work", "places"):
        parts = [figure(found, key).value for found in (mine, far)]
        assert None not in parts and sum(p or 0 for p in parts) == figure(whole, key).value, key
    assert figure(far, "at_work").value
    due = [sum(d.due for d in found.days) for found in (whole, mine, far)]
    assert due[0] == due[1] + due[2]
    assert {r.id for r in see(small, "admin").areas} == {1, area}
    refused("area_not_found", see, small, "area_manager", area)
    refused("area_not_found", see, small, "admin", 99)
    # No area at all, no numbers at all.
    nobody = Actor(user(small, "area_manager").id, "x", "area_manager", area_ids=frozenset())
    empty = service.overview(small, nobody, None, "", NOW)
    assert not any(f.value for f in empty.figures) and not empty.industries


def test_private_tickets_are_not_even_counted(small: Session) -> None:
    def late(role: str) -> int | Decimal | None:
        return figure(service.headline(small, actor(small, role), NOW), "late").of

    manager, admin = late("area_manager"), late("admin")
    ticket = small.scalars(
        select(Ticket).where(~Ticket.private, Ticket.status.in_(UNFINISHED)).limit(1)
    ).one()
    ticket.private, ticket.shared = True, False
    small.commit()
    assert late("area_manager") == (manager or 0) - 1 and late("admin") == admin
    # HR counts only what our staff shared with them.
    small.execute(update(Ticket).values(shared=False))
    small.commit()
    assert late("hr") == 0


def test_hr_sees_only_their_industry(small: Session) -> None:
    hr = actor(small, "hr")
    found = service.overview(small, hr, None, "", NOW)
    due, worked = raw_attendance(small, hr.industry_id)
    assert figure(found, "attendance").value == service.percent(worked, due) and due
    own = select(func.count()).where(
        Assignment.industry_id == hr.industry_id,
        ~Assignment.cancelled,
        Assignment.start_date <= TODAY,
        func.coalesce(Assignment.end_date, TODAY) >= TODAY,
    )
    assert figure(found, "at_work").value == small.scalar(own)
    assert not (found.areas or found.industries or found.months)
    assert {f.key for f in found.figures} == {"at_work", "places", "attendance", "late"}
    refused("area_not_found", see, small, "hr", 1)


def test_owner_and_worker_numbers(small: Session) -> None:
    owner = service.headline(small, actor(small, "owner"), NOW)
    assert figure(owner, "staying").value == 3 and figure(owner, "rent").value == 6600
    assert figure(owner, "beds").of == 16
    stranger = Actor(user(small, "hr").id, "x", "owner")
    assert not any(f.value for f in service.headline(small, stranger, NOW))
    me = actor(small, "worker")
    month = register.own_month(small, me, TODAY, NOW)
    assert figure(service.headline(small, me, NOW), "my_days").value == month.worked
    for role in ("owner", "worker"):
        with pytest.raises(AppError) as error:
            see(small, role)
        assert error.value.status == 403


def test_order_of_industries(small: Session) -> None:
    rows = see(small, "admin", sort="places").industries
    assert [r.places for r in rows] == sorted((r.places for r in rows), reverse=True)
    rows = see(small, "admin", sort="attendance").industries
    rates = [r.percent for r in rows]
    known = [p for p in rates if p is not None]
    assert rates[: len(known)] == sorted(known)  # those without any come last


# --- pages


def test_pages(client: TestClient, small: Session) -> None:
    allowed = {"admin", "area_manager", "hr", "payroll"}
    for role in ("admin", "area_manager", "hr", "payroll", "owner", "worker"):
        login(client, role)
        for lang in ("en", "hi"):
            client.get(f"/lang/{lang}")
            home = client.get("/")
            assert home.status_code == 200 and translate(lang, "home.me") in home.text
            assert len(home.content) < 200_000
            page = client.get("/overview?sort=late")
            assert page.status_code == (200 if role in allowed else 403), role
            assert translate(lang, "over.money_help") in page.text or role not in (
                "admin",
                "payroll",
            )
        found = client.get("/api/v1/headline")
        assert found.status_code == 200 and len(found.json()) <= 4
        full = client.get("/api/v1/overview")
        assert full.status_code == (200 if role in allowed else 403)
        if role in ("area_manager", "hr"):
            text_of = client.get("/overview").text
            assert translate("hi", "fig.net") not in text_of
            assert full.json()["months"] == []
            assert not {"net", "own"} & {f["key"] for f in full.json()["figures"]}
    login(client, "area_manager")
    for wrong in ("99", "x", "-1"):
        assert client.get(f"/overview?area={wrong}").status_code == 404
    assert client.get("/overview?area=1&page=9").status_code == 200
    assert client.get("/api/v1/overview?area=99").status_code == 404


def test_first_day_of_everything(client: TestClient, small: Session) -> None:
    """Before there is any attendance, wage run or invoice."""
    small.execute(text("TRUNCATE attendance_sheet, wage_run, ticket, demand CASCADE"))
    small.commit()
    found = see(small, "admin")
    assert figure(found, "attendance").value is None and figure(found, "net").value is None
    assert len(found.days) == service.DAYS and not found.months
    assert found.days[0].day == TODAY - timedelta(days=1) > date(2020, 1, 1)
    for role in ("admin", "hr", "payroll"):
        login(client, role)
        assert client.get("/overview").status_code == 200
        assert client.get("/").status_code == 200
