import csv
import io
import random
import re
import threading
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import IST, ist_date, utcnow
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.errors import AppError
from app.modules.allocation import service as allocation
from app.modules.allocation.models import AssignmentWage, ContributionRate, MinimumWage
from app.modules.attendance import register
from app.modules.attendance.models import Attendance, AttendanceSheet
from app.modules.attendance.register import Mark
from app.modules.payroll import bank, repository, service
from app.modules.payroll.calculation import (
    Change,
    Earned,
    Entry,
    Rates,
    earn,
    last_day,
    month_days,
    pay,
)
from app.modules.payroll.models import Adjustment, BankAccount, Deduction, Payslip, WageRun
from app.web.render import rupees
from tests.conftest import MemorySms
from tests.helpers import PHONES, csrf, login, post
from tests.test_attendance import actor, plant, refused, shift, staff, user  # noqa: F401
from tests.test_imports import admin, as_csv, imported, rows, upload  # noqa: F401

MONTH = service.last_month(ist_date(utcnow()))
NEXT = (MONTH + timedelta(days=31)).replace(day=1)
LATER = datetime.combine((NEXT + timedelta(days=62)).replace(day=2), time(9), IST)
D = Decimal
RATES = Rates(
    {
        "EPF_WORKER": D(12),
        "EPF_EMPLOYER": D(12),
        "EPF_CHARGES": D(1),
        "ESIC_WORKER": D("0.75"),
        "ESIC_EMPLOYER": D("3.25"),
    },
    D(25000),
)


# --- the arithmetic


def entries(month: date, wage: str, marks: dict[int, tuple[str, str]] | None = None) -> list[Entry]:
    """Sundays off, every other day worked, except for the given days."""
    found = []
    for day in month_days(month):
        usual = ("WEEKLY_OFF" if day.weekday() == 6 else "PRESENT", "0")
        status, hours = (marks or {}).get(day.day, usual)
        found.append(Entry(day, status, D(hours), D(wage)))
    return found


def always(_: date) -> bool:
    return True


def test_a_day_is_a_26th() -> None:
    marks = {2: ("ABSENT", "0"), 3: ("HALF_DAY", "0"), 4: ("PRESENT", "2")}
    # November 2026 has 5 Sundays: 25 working days, one of them missed and one half.
    month = date(2026, 11, 1)
    work = earn(month, entries(month, "7800", marks), always)
    assert work.paid_days == D("23.5")
    assert work.basic == D("7050.00")  # 300 a day
    assert work.overtime == D("150.00")  # 2 hours at twice 37.50


def test_a_full_month_is_never_below_the_monthly_wage() -> None:
    february = date(2026, 2, 1)
    assert earn(february, entries(february, "7800"), always).basic == D("7800.00")  # 24 days
    missed = entries(february, "7800", {3: ("ABSENT", "0")})
    assert earn(february, missed, always).basic == D("6900.00")
    joined = earn(february, entries(february, "7800")[1:], lambda day: day.day > 1)
    assert joined.basic == D("7200.00")
    december = date(2026, 12, 1)
    assert earn(december, entries(december, "7800"), always).basic == D("8100.00")  # 27 days
    raised = entries(february, "7800")[:14] + entries(february, "8840")[14:]
    assert earn(february, raised, always).basic == D("8320.00")  # half the month each


def slip(basic: str, overtime: str = "0", owed: Any = (), other: str = "0", **who: bool) -> Any:
    cover = {"has_epf": True, "has_esic": True, **who}
    return pay(Earned(basic=D(basic), overtime=D(overtime)), owed, D(other), RATES, **cover)


def test_contributions() -> None:
    found = slip("8000", "1000")
    assert (found.epf, found.esic, found.net) == (960, 60, 7980)  # not on overtime
    assert (found.employer_epf, found.employer_esic) == (960 + 80, 260)
    assert slip("8001").esic == 61  # rounded up
    assert slip("3000", "5000").epf == 480  # overtime above half counts: 12% of 4,000
    assert slip("30000").epf == 3000  # up to the ceiling
    assert slip("8000", has_epf=False, has_esic=False).net == 8000


def test_rupees_are_grouped_the_indian_way() -> None:
    shown = {"0": "₹0", "999": "₹999", "8534.5": "₹8,534.50", "819240": "₹8,19,240",
             "12345678.9": "₹1,23,45,678.90", "-100000": "-₹1,00,000"}  # fmt: skip
    assert {value: rupees(D(value)) for value in shown} == shown


def test_recovery_stays_within_half() -> None:
    past = date(2026, 1, 1)
    found = slip("1000", owed=[Change(past, D(-5000), D(0))])
    assert found.recovered > 0
    assert 2 * (found.gross - found.net) <= found.gross
    assert found.changes == (Change(past, -found.recovered, D(0)),)
    owed = [Change(past, D(500), D(-100))]
    both = slip("8000", owed=owed)
    assert (both.arrears, both.recovered, both.gross) == (500, 100, 8500)
    assert slip("0", owed=[Change(past, D(1), D(0))]).net == 1


def test_any_payslip_adds_up() -> None:
    rng = random.Random(7)

    def some(limit: int) -> Decimal:
        return D(rng.randrange(limit * 100)) / 100 if rng.random() < 0.8 else D(0)

    for _ in range(5000):
        owed = [
            Change(date(2026, n, 1), some(4000) - some(4000), some(900) - some(900))
            for n in range(1, rng.randrange(1, 4))
        ]
        found = pay(Earned(basic=some(30000), overtime=some(9000)), owed, some(9000), RATES,
                    rng.random() < 0.8, rng.random() < 0.8)  # fmt: skip
        cut = found.epf + found.esic + found.recovered + found.other
        assert found.gross == found.basic + found.overtime_pay + found.arrears
        assert found.net == found.gross - cut >= 0
        assert 2 * cut <= found.gross
        assert min(found.epf, found.esic, found.recovered, found.other, found.arrears) >= 0
        settled = sum((c.basic + c.overtime for c in found.changes), D(0))
        assert settled == found.arrears - found.recovered


# --- runs


def fill_month(
    session: Session, month: date, special: dict[tuple[int, int], tuple[str, str]] | None = None
) -> None:
    """Approved attendance for everyone: Sundays off, other days worked, except (worker, day)."""
    a, people = shift(session), staff(session)
    found_jobs = allocation.at_industry(session, a.industry_id, month, last_day(month))
    jobs = {j.worker_id: j for j in found_jobs}
    for day in month_days(month):
        sheet = AttendanceSheet(
            area_id=a.area_id,
            industry_id=a.industry_id,
            shift_id=a.id,
            work_date=day,
            status="SUBMITTED",
            version=1,
            submitted_by=user(session, "hr").id,
            submitted_at=utcnow(),
        )
        session.add(sheet)
        session.flush()
        found = []
        for worker in people:
            if worker not in jobs or day < jobs[worker].start_date:
                continue
            usual = ("WEEKLY_OFF" if day.weekday() == 6 else "PRESENT", "0")
            status, hours = (special or {}).get((worker, day.day), usual)
            if status:
                found.append(
                    {
                        "area_id": a.area_id,
                        "sheet_id": sheet.id,
                        "worker_id": worker,
                        "assignment_id": jobs[worker].id,
                        "work_date": day,
                        "status": status,
                        "overtime": D(hours),
                    }
                )
        session.execute(insert(Attendance), found)
        manager = user(session, "area_manager").id
        sheet.status, sheet.approved_by, sheet.approved_at = "APPROVED", manager, utcnow()
    session.commit()


def run_of(session: Session, month: date = MONTH) -> WageRun:
    """The demo industry's run, calculated now."""
    who = actor(session, "payroll")
    service.start_all(session, who, month, LATER)
    session.expire_all()
    run = session.scalars(
        select(WageRun).where(
            WageRun.month == month, WageRun.industry_id == user(session, "hr").industry_id
        )
    ).one()
    if run.status == "DRAFT":
        service.calculate(session, who, run.id, LATER)
    return run


def lock_run(session: Session, month: date = MONTH) -> WageRun:
    run = run_of(session, month)
    assert not run.blocked, run.problems
    service.submit(session, actor(session, "payroll"), run.id, run.version, LATER)
    service.approve(session, actor(session, "admin"), run.id, run.version, LATER)
    return run


def codes(run: WageRun) -> set[str]:
    return {p["code"] for p in run.problems}


def pays(session: Session, run: WageRun, worker: int) -> Payslip:
    session.expire_all()
    return session.get_one(Payslip, (run.id, worker))


def test_from_calculation_to_payslip(
    client: TestClient, plant: Session, sms: MemorySms  # noqa: F811
) -> None:  # fmt: skip
    me, *_ = staff(plant)
    fill_month(plant, MONTH)
    month = f"{MONTH:%Y-%m}"
    login(client, "payroll")
    assert post(client, "/payroll", action="start", month=f"{ist_date(utcnow()):%Y-%m}") == 409
    assert post(client, "/payroll", action="start", month=month) == 303
    run = run_of(plant)
    assert plant.scalar(select(func.count(Payslip.worker_id)).where(Payslip.run_id == run.id)) == 10
    others = plant.scalars(select(WageRun).where(WageRun.id != run.id)).all()
    assert len(others) == 11 and all("DAYS_MISSING" in codes(r) for r in others)
    page = f"/payroll/runs/{run.id}"
    for path in ("/payroll", page, f"{page}/{me}", f"{page}/register.csv"):
        assert client.get(path).status_code == 200
    assert post(client, f"/payroll/runs/{others[0].id}", action="submit",
                version=others[0].version) == 409  # fmt: skip
    login(client, "worker")
    assert client.get(f"/my-pay/{run.id}").status_code == 404  # not before it is locked
    login(client, "payroll")
    seen = {"version": run.version}
    assert post(client, page, action="submit", version=run.version - 1) == 409
    assert post(client, page, action="submit", **seen) == 303
    assert post(client, page, action="approve", **seen) == 409  # needs a second person
    assert post(client, f"{page}/bank-file") == 409
    login(client, "admin")
    assert post(client, page, action="send_back", reason="") == 400
    assert post(client, page, action="send_back", reason="Check overtime") == 303
    login(client, "payroll")
    assert "Check overtime" in client.get(page).text
    ticked = f"{run.id}:{run.version}"
    assert post(client, "/payroll", action="submit", month=month, runs=[ticked]) == 200
    login(client, "admin")
    assert post(client, "/payroll", action="approve", month=month, runs=[ticked]) == 200
    assert post(client, "/payroll", action="approve", month=month, runs=[ticked]) == 409
    assert run_of(plant).status == "APPROVED"
    assert post(client, page, action="calculate") == 409
    login(client, "worker")
    assert client.get("/my-pay").status_code == 200
    assert client.get(f"/my-pay/{run.id}").status_code == 200
    [mine] = client.get("/api/v1/payslips/mine").json()
    assert D(mine["net"]) == pays(plant, run, me).net > 0


def test_only_payroll_and_admin(client: TestClient, plant: Session) -> None:  # noqa: F811
    me, other, *_ = staff(plant)
    fill_month(plant, MONTH)
    run = lock_run(plant)
    page = f"/payroll/runs/{run.id}"
    for role in ("worker", "hr", "owner", "area_manager"):
        login(client, role)
        for path in ("/payroll", page, f"{page}/{me}", f"{page}/register.csv", "/payroll/bank"):
            assert client.get(path).status_code == 403, (role, path)
        assert post(client, "/payroll", action="start", month="2026-01") == 403
        assert post(client, page, action="calculate") == 403
        assert post(client, f"{page}/{me}", action="add", kind="ADVANCE") in (403, 404)
        assert post(client, f"{page}/bank-file") == 403
        assert post(client, "/payroll/bank", action="correct", accounts=[1]) == 403
        assert client.get(f"/api/v1/wage-runs?month={MONTH}").status_code == 403
        if role != "worker":
            assert client.get("/my-pay").status_code == 403
        if role not in ("area_manager",):
            assert client.get(f"/workers/{other}/bank").status_code == 403
    # A worker of another industry has no payslip here.
    stranger = plant.scalar(select(Payslip.worker_id).where(Payslip.run_id != run.id).limit(1))
    assert stranger is None or stranger != me
    plant.execute(update(user(plant, "worker").__class__)
                  .where(user(plant, "worker").__class__.phone == PHONES["worker"])
                  .values(worker_id=max(staff(plant)) + 1))  # fmt: skip
    plant.commit()
    login(client, "worker")
    assert client.get(f"/my-pay/{run.id}").status_code == 404


def test_same_input_same_result(plant: Session) -> None:  # noqa: F811
    me, other, *_ = staff(plant)
    fill_month(plant, MONTH, {(me, 3): ("HALF_DAY", "1.5"), (other, 4): ("ABSENT", "0")})
    run = run_of(plant)
    first = repository.stored(plant, run.id)
    assert service.start_all(plant, actor(plant, "admin"), MONTH, LATER)  # opens nothing twice
    service.calculate_job(plant, run.id, LATER)
    service.calculate_job(plant, run.id, LATER)
    assert repository.stored(plant, run.id) == first
    days = plant.scalar(select(func.sum(Payslip.paid_days)).where(Payslip.run_id == run.id))
    counted = plant.scalar(
        select(func.count()).where(
            Attendance.work_date.between(MONTH, last_day(MONTH)),
            Attendance.status.in_(["PRESENT", "PAID_LEAVE", "HOLIDAY"]),
        )
    )
    assert counted and days == counted + D("0.5")


def test_what_stops_a_run(plant: Session) -> None:  # noqa: F811
    me, *_ = staff(plant)
    fill_month(plant, MONTH, {(me, 3): ("", "0")})
    run = run_of(plant)
    assert run.blocked and codes(run) == {"DAYS_MISSING"}
    payroll, manager = actor(plant, "payroll"), actor(plant, "area_manager")
    refused("run_blocked", service.submit, plant, payroll, run.id, run.version, LATER)
    plant.rollback()
    hr = actor(plant, "hr")
    assert register.blank_days(plant, hr, shift(plant).industry_id, MONTH, utcnow()) == [
        (MONTH.replace(day=3), 1)
    ]
    # Another shift's sheet that is not approved yet.
    register.send(plant, hr, shift(plant, "B").id, MONTH.replace(day=3), {me: Mark("PRESENT")},
                  datetime.combine(MONTH.replace(day=20), time(9), IST))  # fmt: skip
    assert codes(run_of(plant)) == {"SHEETS_WAITING"}
    waiting = select(AttendanceSheet).where(AttendanceSheet.status == "SUBMITTED")
    sheet = plant.scalars(waiting).one()
    register.approve(plant, manager, {sheet.id: sheet.version}, utcnow())
    assert not run_of(plant).blocked
    plant.add(
        MinimumWage(
            state="Rajasthan",
            wage_class="UNSKILLED",
            monthly=D(19000),
            effective_from=MONTH.replace(day=10),
            source_url="https://example.org/x",
        )
    )
    plant.commit()
    run = run_of(plant)
    assert codes(run) == {"BELOW_MINIMUM"} and not run.blocked
    low = next(p["worker_id"] for p in run.problems)
    first_days = [d for d in month_days(MONTH) if d.day < 10 and d.weekday() != 6]
    found = pays(plant, run, low)
    later = found.paid_days - len(first_days)
    assert found.monthly == 19000 and found.basic > later * 19000 / 26  # the minimum is paid


def test_unverified_figures_stop_production(
    plant: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    fill_month(plant, MONTH)
    monkeypatch.setattr(get_settings(), "app_env", "production")
    assert {"RATE_UNVERIFIED", "NO_MINIMUM"} <= codes(run_of(plant)) and run_of(plant).blocked
    monkeypatch.undo()
    plant.execute(delete(ContributionRate).where(ContributionRate.kind == "EPF_WORKER"))
    plant.commit()
    refused("rate_missing", run_of, plant)


def test_attendance_changed_before_approval(plant: Session) -> None:  # noqa: F811
    me, *_ = staff(plant)
    fill_month(plant, MONTH)
    run, payroll, admin_ = run_of(plant), actor(plant, "payroll"), actor(plant, "admin")
    manager = actor(plant, "area_manager")
    day = next(d for d in month_days(MONTH) if d.weekday() != 6)
    register.correct(plant, manager, me, day, Mark("ABSENT"), None, "Gate book", utcnow())
    refused("run_changed", service.submit, plant, payroll, run.id, run.version, LATER)
    plant.rollback()
    plant.refresh(run)  # calculated again, to be looked at
    service.submit(plant, payroll, run.id, run.version, LATER)
    register.correct(plant, manager, me, day, Mark("HALF_DAY"), None, "Gate book", utcnow())
    refused("run_outdated", service.approve, plant, admin_, run.id, run.version, LATER)
    plant.rollback()
    refused("run_moved_on", service.calculate, plant, payroll, run.id, LATER)


def test_changes_after_the_lock_are_settled_once(plant: Session) -> None:  # noqa: F811
    more, less, *_ = staff(plant)
    day = next(d for d in month_days(MONTH) if d.weekday() != 6)
    fill_month(plant, MONTH, {(more, day.day): ("ABSENT", "0")})
    first = lock_run(plant)
    old = {w: pays(plant, first, w).net for w in (more, less)}
    manager = actor(plant, "area_manager")
    register.correct(plant, manager, more, day, Mark("PRESENT", D(2)), None, "Gate book", utcnow())
    register.correct(plant, manager, less, day, Mark("ABSENT"), None, "Gate book", utcnow())
    fill_month(plant, NEXT)
    second = lock_run(plant, NEXT)
    assert pays(plant, first, more).net == old[more]  # the locked payslip stays
    up, down = pays(plant, second, more), pays(plant, second, less)
    assert up.arrears > 0 and up.recovered == 0
    assert down.recovered > 0 and down.arrears == 0
    changes = {a.worker_id: a for a in plant.scalars(select(Adjustment))}
    assert changes.keys() == {more, less}
    assert changes[more].month == MONTH and changes[more].overtime > 0
    third_month = (NEXT + timedelta(days=31)).replace(day=1)
    fill_month(plant, third_month)
    third = lock_run(plant, third_month)
    assert not plant.scalar(select(func.count()).where(Adjustment.run_id == third.id))


def test_database_locks_an_approved_run(plant: Session) -> None:  # noqa: F811
    me, *_ = staff(plant)
    fill_month(plant, MONTH)
    run = lock_run(plant)
    copy = {
        **{c.name: getattr(pays(plant, run, me), c.name) for c in Payslip.__table__.columns},
        "worker_id": max(staff(plant)) + 1,
    }
    owner = user(plant, "admin").id
    for statement in (
        update(Payslip).where(Payslip.run_id == run.id).values(basic=1),
        delete(Payslip).where(Payslip.run_id == run.id),
        insert(Payslip).values(copy),
        insert(Adjustment).values(run_id=run.id, worker_id=me, month=MONTH, basic=1, overtime=0),
        insert(Deduction).values(
            run_id=run.id, worker_id=me, kind="ADVANCE", amount=1, note="x", created_by=owner
        ),
        update(WageRun).where(WageRun.id == run.id).values(status="SUBMITTED", approved_by=None),
        delete(WageRun).where(WageRun.id == run.id),
    ):
        with pytest.raises(DBAPIError, match="locked"):
            plant.execute(statement)
        plant.rollback()


def test_deductions(client: TestClient, plant: Session) -> None:  # noqa: F811
    me, *_ = staff(plant)
    fill_month(plant, MONTH)
    run = run_of(plant)
    before = pays(plant, run, me).net
    page = f"/payroll/runs/{run.id}/{me}"
    login(client, "payroll")
    for kind in ("RENT", "FEE", "FINE", ""):
        assert post(client, page, action="add", kind=kind, amount="10", note="x") == 400
    assert post(client, page, action="add", kind="ADVANCE", amount="-5", note="x") == 400
    assert post(client, page, action="add", kind="ADVANCE", amount="500", note=" ") == 400
    for _ in range(2):  # a repeated tap sets it once
        assert post(client, page, action="add", kind="ADVANCE", amount="500", note="5 Nov") == 303
    assert pays(plant, run, me).net == before - 500
    assert post(client, page, action="add", kind="ADVANCE", amount="9000", note="x") == 303
    found = pays(plant, run, me)
    assert 2 * (found.gross - found.net) <= found.gross
    assert "DEDUCTION_TOO_HIGH" in codes(run_of(plant)) and run_of(plant).blocked
    assert post(client, page, action="remove", kind="ADVANCE") == 303
    assert pays(plant, run, me).net == before
    with pytest.raises(DBAPIError):
        plant.execute(
            insert(Deduction).values(
                run_id=run.id, worker_id=me, kind="RENT", amount=1, note="x", created_by=1
            )
        )
    plant.rollback()


def test_two_approvals_at_once(plant: Session) -> None:  # noqa: F811
    fill_month(plant, MONTH)
    run = run_of(plant)
    service.submit(plant, actor(plant, "payroll"), run.id, run.version, LATER)
    who, run_id, version = actor(plant, "admin"), run.id, run.version
    gate, results = threading.Barrier(2), []

    def go() -> None:
        with Session(get_engine()) as session:
            gate.wait()
            try:
                service.approve(session, who, run_id, version, LATER)
                results.append("ok")
            except AppError as exc:
                results.append(exc.code)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["ok", "run_moved_on"]


def test_a_long_batch_stops_in_time(
    plant: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fill_month(plant, MONTH)
    run = run_of(plant)
    monkeypatch.setattr(service, "BATCH_SECONDS", -1)
    chosen = {run.id: run.version}
    result = service.many(plant, actor(plant, "payroll"), "submit", chosen, LATER)
    assert result == (0, "more_left") and run_of(plant).status == "DRAFT"


def test_raise_everyone_to_a_new_minimum(client: TestClient, plant: Session) -> None:  # noqa: F811
    me, *_ = staff(plant)
    fill_month(plant, MONTH)
    first = lock_run(plant)
    for wage_class in ("UNSKILLED", "SEMI_SKILLED", "SKILLED"):
        plant.add(
            MinimumWage(
                state="Rajasthan",
                wage_class=wage_class,
                monthly=D(13000),
                effective_from=MONTH,
                source_url="https://example.org/x",
            )
        )
    plant.commit()
    login(client, "area_manager")
    assert post(client, "/admin/compliance/raise") == 403
    login(client, "admin")
    assert "/admin/compliance/raise" in client.get("/admin/compliance").text
    for _ in range(2):
        assert post(client, "/admin/compliance/raise") == 303
    plant.expire_all()
    raised = plant.scalars(select(AssignmentWage).where(AssignmentWage.from_date == MONTH)).all()
    assert len(raised) == 120 and {w.monthly for w in raised} == {D(13000)}
    # Two people who only start tomorrow were not raised, which the next run notices.
    fill_month(plant, NEXT)
    second = run_of(plant, NEXT)
    assert codes(second) == {"BELOW_MINIMUM"} and len(second.problems) == 2
    assert not second.blocked
    days = pays(plant, first, me).paid_days
    due = (D(13000) * days / 26).quantize(D("0.01"))
    owed = max(due, D(13000)) - pays(plant, first, me).basic
    assert pays(plant, second, me).arrears == owed


# --- bank details


def test_bank_details(client: TestClient, plant: Session, sms: MemorySms) -> None:  # noqa: F811
    me, other, *_ = staff(plant)
    plant.execute(text("TRUNCATE bank_account"))
    plant.commit()
    good = {
        "holder_name": "Amit Singh",
        "account_number": "0012 3456 7890",
        "account_again": "001234567890",
        "ifsc": "abcd0123456",
    }
    page = f"/workers/{me}/bank"
    login(client, "area_manager")
    for wrong in ({"account_again": "001234567891"}, {"ifsc": "ABCD1123456"},
                  {"account_number": "123", "account_again": "123"}):  # fmt: skip
        assert post(client, page, **{**good, **wrong}) == 400
    assert post(client, page, **good) == 303
    assert "001234567890" not in client.get(page).text  # only the last four digits
    row = plant.scalars(select(BankAccount)).one()
    login(client, "admin")
    assert post(client, page, **{**good, "account_number": "999999999",
                                 "account_again": "999999999"}) == 303  # fmt: skip
    plant.expire_all()
    assert plant.get_one(BankAccount, row.id).status == "REFUSED"
    mine = plant.scalars(select(BankAccount).where(BankAccount.status == "WAITING")).one()
    assert post(client, "/payroll/bank", action="correct", accounts=[mine.id]) == 400  # own entry
    login(client, "payroll")
    assert "999999999" in client.get("/payroll/bank").text
    sms.sent.clear()
    assert post(client, "/payroll/bank", action="correct", accounts=[mine.id]) == 303
    assert not sms.sent  # the first account is no change
    login(client, "area_manager")
    assert post(client, page, **good) == 303
    assert post(client, f"/workers/{other}/bank", **good) == 303
    newest = plant.scalars(select(BankAccount.id).where(BankAccount.status == "WAITING")).all()
    login(client, "payroll")
    assert "same account" in client.get("/payroll/bank").text
    assert bank.checked(plant, [me])[me].account_number == "999999999"  # the old one until checked
    sms.sent.clear()
    assert post(client, "/payroll/bank", action="correct", accounts=list(newest)) == 303
    assert [phone for phone, _ in sms.sent] == [PHONES["worker"]]
    logged = plant.scalars(select(AuditLog).where(AuditLog.entity == "bank_account")).all()
    assert logged and not any("001234567890" in str(entry.changes) for entry in logged)


def test_bank_file(client: TestClient, plant: Session) -> None:  # noqa: F811
    fill_month(plant, MONTH)
    run = lock_run(plant)
    ready = bank.checked(plant, staff(plant))
    assert len(ready) == 6  # of ten: three wait for a check and one has none
    login(client, "payroll")
    form = {"csrf_token": csrf(client)}
    first = client.post(f"/payroll/runs/{run.id}/bank-file", data=form)
    assert first.status_code == 200
    lines = list(csv.DictReader(io.StringIO(first.content.decode("utf-8-sig"))))
    assert len(lines) == 6 == len({line["reference"] for line in lines})
    paid = {line["account_number"]: D(line["amount"]) for line in lines}
    assert paid == {a.account_number: pays(plant, run, w).net for w, a in ready.items()}
    assert client.post(f"/payroll/runs/{run.id}/bank-file", data=form).content == first.content
    exports = select(func.count()).where(AuditLog.action == "export")
    assert plant.scalar(exports) == 2


def test_bank_import(admin: TestClient, plant: Session) -> None:  # noqa: F811
    me, other, *_ = staff(plant)
    names = {w: f"SAMPLE-W{w:05}" for w in (me, other)}
    plant.execute(text("TRUNCATE bank_account"))
    plant.commit()
    login(admin, "admin")
    head = ["Worker Code", "Name", "Account No", "IFSC"]
    content = as_csv(
        [
            [names[me], "Amit Singh", "123456789012", "ABCD0123456"],
            [names[other], "Bablu Das", "1234567890123450", "ABCD0123456"],
            [names[me], "Amit Singh", "123456789012", "ABCD0123456"],
            ["NOBODY", "Some One", "123456789013", "ABCD0123456"],
            [names[other], "Bablu Das", "1.23E+11", "ABCD0123456"],
        ],
        head,
    )
    batch = upload(admin, "bank", content)
    found = rows(plant, batch.id)
    assert [found[n][0] for n in sorted(found)] == ["VALID", "WARNING", "ERROR", "ERROR", "ERROR"]
    assert post(admin, f"/admin/imports/{batch.id}", action="confirm") in (303, 404, 405)
    page = admin.get(f"/admin/imports/{batch.id}").text
    assert "123456789013" not in page
    action = re.search(r'action="(/admin/imports/\d+/\w+)"', page)
    if action:
        post(admin, action[1])
    accounts = plant.scalars(select(BankAccount)).all()
    assert [a.worker_id for a in accounts] == [me] and accounts[0].status == "WAITING"


# --- pages


def test_pages_in_both_languages(client: TestClient, small: Session, sms: MemorySms) -> None:
    """The seed completes last month for the demo industry."""
    run = run_of(small)
    assert not run.blocked, run.problems
    me = user(small, "worker").worker_id
    assert me
    run_page, slip_page = f"/payroll/runs/{run.id}", f"/payroll/runs/{run.id}/{me}"
    lock_run(small)
    pages = {
        "payroll": ["/", "/payroll", run_page, slip_page, "/payroll/bank"],
        "admin": ["/", "/payroll", run_page, "/admin/wages", f"/workers/{me}/bank"],
        "worker": ["/", "/my-pay", f"/my-pay/{run.id}", "/my-days"],
        "hr": [f"/attendance?day={MONTH}", "/attendance"],
    }
    for role, paths in pages.items():
        login(client, role)
        for lang in ("en", "hi"):
            client.get(f"/lang/{lang}")
            for path in paths:
                response = client.get(path)
                assert response.status_code == 200, path
                assert len(response.content) < 200_000


def test_the_day_wages_went_to_the_bank(client: TestClient, plant: Session) -> None:  # noqa: F811
    fill_month(plant, MONTH)
    run, today = run_of(plant, MONTH), ist_date(utcnow())
    who = actor(plant, "payroll")
    refused("run_moved_on", service.mark_sent, plant, who, run.id, today, utcnow())
    plant.rollback()
    run = lock_run(plant)
    approved = ist_date(LATER)
    for day in (None, approved - timedelta(days=1), approved + timedelta(days=2)):
        refused("sent_day", service.mark_sent, plant, who, run.id, day, LATER + timedelta(days=1))
        plant.rollback()
    login(client, "worker")
    assert "बैंक को भेजा गया" not in client.get("/my-pay").text
    service.mark_sent(plant, who, run.id, approved, LATER + timedelta(days=1))
    service.mark_sent(plant, who, run.id, approved, LATER + timedelta(days=1))
    assert f"{approved:%d/%m/%Y}" in client.get("/my-pay").text
    login(client, "hr")
    assert post(client, f"/payroll/runs/{run.id}", action="sent", sent_on=str(approved)) == 403
