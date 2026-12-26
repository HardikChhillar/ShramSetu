import csv
import io
import threading
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import ist_date, utcnow
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.errors import AppError
from app.modules.allocation.models import ContributionRate
from app.modules.auth.models import User
from app.modules.billing import service
from app.modules.billing.gst import (
    STATES,
    amount,
    check_digit,
    clean_gstin,
    financial_year,
    work_out,
)
from app.modules.billing.models import BillingTerms, Invoice, Seller
from app.modules.industries.models import Industry
from app.modules.payroll import service as payroll
from app.modules.payroll.models import Payslip, WageRun
from app.modules.workers.models import Worker
from app.sample.billing import fake_gstin
from tests.conftest import MemorySms
from tests.helpers import PHONES, csrf, login, post
from tests.test_attendance import actor, plant, refused, staff, user  # noqa: F401
from tests.test_imports import admin, as_csv, rows, upload  # noqa: F401
from tests.test_payroll import MONTH, fill_month, lock_run

D = Decimal
IRN = "ab" * 32


def cells(content: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))


@pytest.fixture
def locked(plant: Session) -> WageRun:  # noqa: F811
    """The demo industry's locked wages of last month. Its first two people missed a day."""
    me, other, *_ = staff(plant)
    fill_month(plant, MONTH, {(me, 3): ("HALF_DAY", "2"), (other, 4): ("ABSENT", "0")})
    return lock_run(plant)


def total_of(session: Session, run: WageRun) -> str:
    bill = service.preview(session, actor(session, "payroll"), run.id, ist_date(utcnow()))
    assert bill.problem is None and bill.amounts
    return str(bill.amounts.total)


def issued(session: Session, run: WageRun) -> Invoice:
    who = actor(session, "payroll")
    return service.issue(session, who, run.id, total_of(session, run), utcnow())


# --- the arithmetic


def test_gst_numbers() -> None:
    # A widely published example of the check digit.
    assert check_digit("27AAPFU0939F1Z") == "V"
    assert clean_gstin(" 27aapfu0939f1zv ") == "27AAPFU0939F1ZV"
    for wrong in ("27AAPFU0939F1ZW", "27AAPFU0993F1ZV", "99AAPFU0939F1ZV", "27AAPFU0939F1Z", ""):
        assert clean_gstin(wrong) is None
    assert all(clean_gstin(fake_gstin(code, 7)) for code in STATES)


def test_amounts() -> None:
    cost = (100, D("819240.00"), D("106000.00"), D("26600.00"), D(8), D(30), D(18))
    here = work_out(*cost, True)
    assert here.margin == D("65539.20") and here.fee == 3000
    assert here.taxable == D("1020379.20")
    assert here.cgst == here.sgst == D("91834.13") and here.igst == 0
    assert here.total == D("1204047.46")
    away = work_out(*cost, False)
    assert away.igst == D("183668.26") and away.cgst == away.sgst == 0
    assert [amount(x) for x in ("8%", "0", "1,200.50", "-1", "x")] == [
        8, 0, D("1200.50"), None, None,
    ]  # fmt: skip


def test_financial_year() -> None:
    days = {date(2026, 3, 31): "25-26", date(2026, 4, 1): "26-27", date(2100, 1, 1): "99-00"}
    assert {day: financial_year(day) for day in days} == days


# --- issuing


def test_from_locked_wages_to_invoice(client: TestClient, plant: Session) -> None:  # noqa: F811
    month = f"{MONTH:%Y-%m}"
    fill_month(plant, MONTH)
    login(client, "payroll")
    draft = payroll.start_all(plant, actor(plant, "payroll"), MONTH, utcnow())[0]
    assert client.get(f"/billing/runs/{draft}").status_code == 409  # not locked yet
    run = lock_run(plant)
    page = f"/billing/runs/{run.id}"
    assert "Aravali" in client.get(f"/billing?month={month}").text
    assert client.get(page).status_code == 200
    total = total_of(plant, run)
    assert post(client, page, total="1.00") == 409
    assert post(client, "/billing", month=month) == 409
    assert post(client, "/billing", month=month, runs=[f"{run.id}:{total}"]) == 200
    assert post(client, "/billing", month=month, runs=[f"{run.id}:{total}"]) == 409  # second tap
    assert post(client, page, total=total) == 409
    [invoice] = plant.scalars(select(Invoice)).all()
    assert invoice.number == f"SS/{financial_year(ist_date(utcnow()))}/00001"
    slips = plant.scalars(select(Payslip).where(Payslip.run_id == run.id)).all()
    assert invoice.wages == sum(s.gross for s in slips)
    assert invoice.employer_epf == sum(s.employer_epf for s in slips)
    assert invoice.people == 10 and invoice.fee == 300
    assert invoice.margin == (invoice.wages * 8 / 100).quantize(D("0.01"))
    shown = client.get(f"/billing/invoices/{invoice.id}").text
    for part in (invoice.number, invoice.buyer_gstin, invoice.seller_gstin, "998513", "CGST"):
        assert part in shown
    assert client.get(page, follow_redirects=False).status_code == 303


def test_fee_only_for_people_with_a_paid_day(plant: Session) -> None:  # noqa: F811
    absent = staff(plant)[1]
    days = {(absent, n): ("ABSENT", "0") for n in range(1, 32)}
    fill_month(plant, MONTH, days)
    invoice = issued(plant, lock_run(plant))
    assert invoice.people == 9 and invoice.fee == 270


def test_what_stops_an_invoice(
    plant: Session, locked: WageRun, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    who, today = actor(plant, "payroll"), ist_date(utcnow())
    run_id, total = locked.id, total_of(plant, locked)

    def stopped(code: str) -> None:
        assert service.preview(plant, who, run_id, today).problem == code
        refused(code, service.issue, plant, who, run_id, total, utcnow())
        plant.rollback()

    monkeypatch.setattr(get_settings(), "app_env", "production")
    stopped("gst_unverified")
    monkeypatch.undo()
    kept = plant.scalars(select(BillingTerms).where(BillingTerms.industry_id == 1)).one()
    values = {c.name: getattr(kept, c.name) for c in BillingTerms.__table__.columns}
    plant.execute(delete(BillingTerms).where(BillingTerms.industry_id == 1))
    plant.commit()
    plant.expunge_all()
    stopped("terms_missing")
    plant.execute(insert(BillingTerms).values(values))
    plant.execute(delete(ContributionRate).where(ContributionRate.kind == "GST"))
    plant.commit()
    stopped("gst_missing")
    plant.execute(delete(Seller))
    plant.commit()
    plant.expunge_all()
    stopped("seller_missing")


def test_gst_does_not_touch_wages(plant: Session) -> None:  # noqa: F811
    plant.execute(delete(ContributionRate).where(ContributionRate.kind == "GST"))
    plant.commit()
    fill_month(plant, MONTH)
    assert not lock_run(plant).blocked


def test_customer_in_another_state_pays_igst(plant: Session, locked: WageRun) -> None:  # noqa: F811
    terms = plant.get_one(BillingTerms, 1)
    terms.gstin = fake_gstin("06", 1)
    plant.commit()
    invoice = issued(plant, locked)
    assert invoice.igst > 0 and invoice.cgst == 0


def test_wages_taken_back_lower_the_bill(plant: Session, locked: WageRun) -> None:  # noqa: F811
    before = payroll.costs(plant, [locked.id])[locked.id]
    slip = {
        **{c.name: 0 for c in Payslip.__table__.columns},
        "run_id": locked.id, "worker_id": max(staff(plant)) + 1, "area_id": 1,
        "monthly": 8000, "basic": 100, "gross": 100, "recovered": 40, "net": 60, "paid_days": 1,
    }  # fmt: skip
    plant.execute(text("SET LOCAL session_replication_role = replica"))
    plant.execute(insert(Payslip).values(slip))
    after = payroll.costs(plant, [locked.id])[locked.id]
    assert (after[0], after[1]) == (before[0] + 1, before[1] + 60)


def test_two_people_issue_at_once(plant: Session, locked: WageRun) -> None:  # noqa: F811
    who, run_id, total = actor(plant, "payroll"), locked.id, total_of(plant, locked)
    gate, results = threading.Barrier(2), []

    def go() -> None:
        with Session(get_engine()) as session:
            gate.wait()
            try:
                results.append(service.issue(session, who, run_id, total, utcnow()).number[-5:])
            except AppError as exc:
                results.append(exc.code)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["00001", "invoice_exists"]
    # The refused one did not use up a number.
    invoice = plant.scalars(select(Invoice)).one()
    service.cancel(plant, actor(plant, "admin"), invoice.id, "Wrong address", utcnow())
    assert issued(plant, locked).number.endswith("/00002")


# --- after issuing


def test_credit_note_and_new_invoice(client: TestClient, plant: Session, locked: WageRun) -> None:  # noqa: F811
    invoice = issued(plant, locked)
    page = f"/billing/invoices/{invoice.id}"
    login(client, "payroll")
    assert post(client, page, action="cancel", reason="Wrong margin") == 403
    login(client, "admin")
    assert post(client, page, action="cancel", reason=" ") == 400
    assert post(client, page, action="cancel", reason="Wrong margin") == 303
    assert post(client, page, action="cancel", reason="Wrong margin") == 409
    plant.expire_all()
    assert invoice.credit_number and invoice.credit_number.startswith("CN/")
    assert "Wrong margin" in client.get(page).text
    form: dict[str, Any] = {
        "legal_name": "Aravali Auto Parts", "address": "Plot 1, Neemrana",
        "gstin": fake_gstin("08", 1), "margin_percent": "0", "worker_fee": "30",
    }  # fmt: skip
    for wrong in ({"gstin": "08AAAAA0001A1ZX"}, {"margin_percent": "101"}, {"address": ""},
                  {"worker_fee": "-1"}, {"legal_name": ""}):  # fmt: skip
        assert post(client, "/billing/terms/1", **{**form, **wrong}) == 400
    assert post(client, "/billing/terms/1", **form) == 303
    second = issued(plant, locked)
    assert second.margin == 0 and second.number != invoice.number
    plant.refresh(invoice)
    assert invoice.margin > 0  # the first keeps what it said
    today = ist_date(utcnow())
    found = cells(client.get(f"/billing/register.csv?month={today:%Y-%m}").content)
    assert [r["document"] for r in found] == ["INVOICE", "CREDIT NOTE", "INVOICE"]
    assert found[1]["against_invoice"] == invoice.number


def test_database_locks_an_invoice(plant: Session, locked: WageRun) -> None:  # noqa: F811
    invoice = issued(plant, locked)
    service.add_irn(plant, actor(plant, "payroll"), invoice.id, IRN)
    service.cancel(plant, actor(plant, "admin"), invoice.id, "Wrong", utcnow())
    this = update(Invoice).where(Invoice.id == invoice.id)
    for statement in (
        this.values(margin=1),
        this.values(buyer_name="Someone else"),
        this.values(irn="cd" * 32),
        this.values(credit_reason="Other"),
        this.values(credit_number=None, credited_on=None, credited_by=None, credit_reason=None),
        delete(Invoice).where(Invoice.id == invoice.id),
    ):
        with pytest.raises(DBAPIError, match="locked"):
            plant.execute(statement)
        plant.rollback()


def test_an_industry_sees_only_its_own_valid_invoices(
    client: TestClient, plant: Session, locked: WageRun  # noqa: F811
) -> None:  # fmt: skip
    plant.execute(update(Seller).values(needs_irn=True))
    plant.commit()
    plant.expire_all()
    invoice = issued(plant, locked)
    page = f"/billing/invoices/{invoice.id}"
    login(client, "hr")
    assert client.get(page).status_code == 404  # no government number yet
    assert invoice.number not in client.get("/invoices").text
    login(client, "payroll")
    assert post(client, page, action="irn", irn="123") == 400
    assert post(client, page, action="irn", irn=IRN.upper()) == 303
    assert post(client, page, action="irn", irn="cd" * 32) == 409
    login(client, "hr")
    assert invoice.number in client.get("/invoices").text
    assert IRN in client.get(page).text
    assert [i["number"] for i in client.get(f"/api/v1/invoices?month={MONTH}").json()] == [
        invoice.number
    ]
    people = client.get(f"{page}/workers.csv")
    listed = cells(people.content)
    assert sum(D(r["wages"]) for r in listed) == invoice.wages
    assert not {"net", "epf", "esic", "account_number"} & listed[0].keys()
    for change in ({"action": "irn", "irn": "cd" * 32}, {"action": "cancel", "reason": "x"}):
        assert post(client, page, **change) == 403
    # The same HR person moved to another industry.
    plant.execute(update(User).where(User.phone == PHONES["hr"]).values(industry_id=2))
    plant.commit()
    login(client, "hr")
    for path in (page, f"{page}/workers.csv", f"/api/v1/invoices/{invoice.id}"):
        assert client.get(path).status_code == 404
    assert client.get(f"/api/v1/invoices?month={MONTH}").json() == []


def test_who_may_do_what(client: TestClient, plant: Session, locked: WageRun) -> None:  # noqa: F811
    total = total_of(plant, locked)
    invoice = issued(plant, locked)
    money = ["/billing", f"/billing/runs/{locked.id}", "/billing/register.csv"]
    settings = ["/billing/seller", "/billing/terms", "/billing/terms/1"]
    for role in ("worker", "owner", "area_manager", "hr"):
        login(client, role)
        for path in money + settings:
            assert client.get(path).status_code == 403, (role, path)
        assert post(client, "/billing", runs=[f"{locked.id}:{total}"]) == 403
        assert post(client, f"/billing/runs/{locked.id}", total=total) == 403
        token = {"X-CSRF-Token": csrf(client)}
        path = f"/api/v1/wage-runs/{locked.id}/invoice"
        assert client.post(path, json={"total": total}, headers=token).status_code == 403
        if role != "hr":
            for path in (f"/billing/invoices/{invoice.id}", "/invoices",
                         f"/billing/invoices/{invoice.id}/workers.csv",
                         f"/api/v1/invoices?month={MONTH}"):  # fmt: skip
                assert client.get(path).status_code == 403, (role, path)
    login(client, "payroll")
    for path in settings:
        assert client.get(path).status_code == 403
        assert post(client, path) in (403, 405)
    login(client, "admin")
    assert client.get("/billing/terms/999").status_code == 404


def test_our_own_details(client: TestClient, plant: Session) -> None:  # noqa: F811
    login(client, "admin")
    good = {"legal_name": "Our Company", "address": "Neemrana", "gstin": fake_gstin("08", 9),
            "sac": "998513", "needs_irn": "yes"}  # fmt: skip
    assert post(client, "/billing/seller", **{**good, "sac": "99"}) == 400
    assert post(client, "/billing/seller", **{**good, "gstin": "x"}) == 400
    assert post(client, "/billing/seller", **good) == 303
    plant.expire_all()
    assert plant.scalars(select(Seller)).one().needs_irn
    assert plant.scalar(select(func.count()).where(AuditLog.entity == "billing_seller"))


def test_import_of_terms(admin: TestClient, plant: Session) -> None:  # noqa: F811
    login(admin, "admin")
    codes = plant.scalars(select(Industry.code).order_by(Industry.id)).all()
    head = ["Industry Code", "Legal Name", "Address", "GSTIN", "Margin %", "Platform Fee"]
    good = fake_gstin("08", 77)
    content = as_csv(
        [
            [codes[0], "New Name Ltd", "Plot 5, Neemrana", good, "7.5", ""],
            [codes[11], "Lotus Ltd", "Plot 6, Neemrana", good, "0", "0"],
            [codes[0], "Again Ltd", "Plot 5, Neemrana", good, "7.5", "30"],
            [codes[2], "Bad Ltd", "Plot 7, Neemrana", "08AAAAA0077A1ZZ", "7.5", "30"],
            ["NOBODY", "None Ltd", "Plot 8, Neemrana", good, "7.5", "30"],
        ],
        head,
    )
    batch = upload(admin, "terms", content)
    found = rows(plant, batch.id)
    assert [found[n][0] for n in sorted(found)] == ["VALID", "VALID", "ERROR", "ERROR", "ERROR"]
    assert post(admin, f"/admin/imports/{batch.id}") == 303
    plant.expire_all()
    first, last = plant.get_one(BillingTerms, 1), plant.get_one(BillingTerms, 12)
    assert (first.legal_name, first.margin_percent, first.worker_fee) == (
        "New Name Ltd", D("7.5"), D(30),
    )  # fmt: skip
    assert last.margin_percent == last.worker_fee == 0
    assert admin.get("/admin/imports/template/terms.csv").status_code == 200


def test_180_days(client: TestClient, plant: Session, locked: WageRun) -> None:  # noqa: F811
    me, other, third, *_ = staff(plant)
    plant.execute(update(Worker).where(Worker.id.in_([me, third])).values(home_state="Bihar"))
    plant.execute(update(Worker).where(Worker.id == other).values(home_state="Rajasthan"))
    plant.execute(text("SET LOCAL session_replication_role = replica"))
    many = update(Payslip).where(Payslip.run_id == locked.id)
    plant.execute(many.where(Payslip.worker_id.in_([me, other])).values(present=179, half_days=1))
    plant.execute(many.where(Payslip.worker_id == third).values(present=179, half_days=0))
    plant.commit()
    today = ist_date(utcnow())
    found, more = payroll.long_serving(plant, actor(plant, "admin"), today, 1)
    assert [(w.id, days) for w, days in found] == [(me, 180)] and not more
    assert payroll.long_serving(plant, actor(plant, "admin"), today + timedelta(400), 1)[0] == []
    manager = actor(plant, "area_manager")
    assert len(payroll.long_serving(plant, manager, today, 1)[0]) == 1
    elsewhere = type(manager)(manager.user_id, "x", "area_manager", frozenset({99}))
    assert payroll.long_serving(plant, elsewhere, today, 1)[0] == []
    login(client, "area_manager")
    assert client.get("/assignments/journey").status_code == 200
    login(client, "hr")
    assert client.get("/assignments/journey").status_code == 403


def test_pages_in_both_languages(client: TestClient, small: Session, sms: MemorySms) -> None:
    run = lock_run(small)
    waiting = f"/billing/runs/{run.id}"
    login(client, "payroll")
    for lang in ("en", "hi"):
        client.get(f"/lang/{lang}")
        assert client.get(waiting).status_code == 200
    invoice = issued(small, run)
    page = f"/billing/invoices/{invoice.id}"
    pages = {
        "payroll": ["/", f"/billing?month={MONTH:%Y-%m}", page],
        "admin": ["/", "/billing", page, "/billing/seller", "/billing/terms", "/billing/terms/12",
                  "/admin/wages", "/admin/imports", "/assignments", "/assignments/journey"],
        "hr": ["/", "/invoices", page],
    }  # fmt: skip
    for role, paths in pages.items():
        login(client, role)
        for lang in ("en", "hi"):
            client.get(f"/lang/{lang}")
            for path in paths:
                response = client.get(path)
                assert response.status_code == 200, path
                assert len(response.content) < 200_000


# --- payments received


def test_payments_and_overdue(client: TestClient, plant: Session, locked: WageRun) -> None:  # noqa: F811
    invoice = issued(plant, locked)
    page, today = f"/billing/invoices/{invoice.id}", ist_date(utcnow())
    who, admin_ = actor(plant, "payroll"), actor(plant, "admin")
    late = today + service.PAY_WITHIN + timedelta(days=1)
    assert not service.unpaid(plant, who, late - timedelta(days=1))[0].overdue
    first = next(x for x in service.unpaid(plant, who, late) if x.invoice.id == invoice.id)
    assert first.overdue and first.owed == invoice.total

    login(client, "payroll")
    tax = {"action": "payment", "kind": "TDS", "sum_paid": "1,000.50", "received_on": str(today)}
    assert post(client, page, **tax) == 303
    assert post(client, page, **tax) == 409  # a double tap
    for change in (
        {"sum_paid": "0"},
        {"sum_paid": "abc"},
        {"kind": "CASH"},
        {"received_on": str(today + timedelta(days=1))},
        {"received_on": str(today - timedelta(days=400))},
    ):
        assert post(client, page, **(tax | change)) == 400, change
    assert post(client, page, **(tax | {"sum_paid": str(invoice.total)})) == 409  # too much
    rest = invoice.total - D("1000.50")
    paid = {"kind": "BANK", "sum_paid": str(rest), "reference": "UTR 1234 5678 9012"}
    assert post(client, page, **(tax | paid)) == 303
    plant.expire_all()
    found = service.balance(plant, invoice, late)
    assert found.owed == 0 and not found.overdue
    assert "9012" not in found.payments[-1].reference
    assert invoice.id not in {x.invoice.id for x in service.unpaid(plant, who, late)}
    assert client.get("/billing/unpaid").status_code == 200

    refused("invoice_has_payments", service.cancel, plant, admin_, invoice.id, "Wrong", utcnow())
    plant.rollback()
    last = found.payments[-1].id
    assert post(client, page, action="remove_payment", payment=str(last)) == 403
    login(client, "hr")
    assert client.get("/billing/unpaid").status_code == 403
    assert post(client, page, **tax) == 403
    login(client, "admin")
    assert post(client, page, action="remove_payment", payment=str(last)) == 303
    assert post(client, page, action="remove_payment", payment=str(last)) == 404
    assert service.balance(plant, invoice, late).owed == rest
