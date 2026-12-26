from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import utcnow
from app.models import Base
from app.modules.schemes import service
from app.modules.schemes.models import Scheme
from app.modules.schemes.service import Person, age_on, match
from app.modules.workers.models import Worker
from tests.helpers import csrf, login, post
from tests.test_attendance import actor, refused

NOW = utcnow()


def scheme(session: Session, name: str) -> Scheme:
    return session.scalars(select(Scheme).where(Scheme.name_en.startswith(name))).one()


def verify_all(session: Session) -> None:
    admin = actor(session, "admin")
    for item in service.everything(session, admin):
        service.verify(session, admin, item.id, item.version, True, NOW)


def form(**changes: Any) -> dict[str, Any]:
    return {
        "name_en": "Test Scheme",
        "name_hi": "जाँच योजना",
        "help_en": "Some help",
        "help_hi": "कुछ मदद",
        "papers_en": "One paper\n\n  Another   paper ",
        "papers_hi": "एक कागज़",
        "source_url": "https://example.gov.in/scheme",
        **changes,
    }


def rule(**changes: Any) -> Scheme:
    empty: dict[str, Any] = {"home_states": [], "work_states": [], "skills": [], "asks": []}
    return Scheme(**(empty | changes))


# --- matching


@pytest.mark.parametrize(
    ("rules", "person", "failed", "unknown"),
    [
        ({}, Person(), [], []),
        ({"min_age": 18, "max_age": 50}, Person(age=18), [], []),
        ({"min_age": 18, "max_age": 50}, Person(age=50), [], []),
        ({"min_age": 18, "max_age": 50}, Person(age=51), ["AGE"], []),
        ({"min_age": 60}, Person(age=59), ["AGE"], []),
        ({"max_age": 40}, Person(), [], ["AGE"]),
        ({"max_wage": Decimal(21000)}, Person(wage=Decimal(21000)), [], []),
        ({"max_wage": Decimal(21000)}, Person(wage=Decimal("21000.01")), ["WAGE"], []),
        ({"max_wage": Decimal(21000)}, Person(), [], ["WAGE"]),
        ({"home_states": ["Bihar"]}, Person(home_state="Bihar"), [], []),
        ({"home_states": ["Bihar"]}, Person(home_state="Odisha"), ["HOME"], []),
        ({"work_states": ["Haryana"]}, Person(work_state="Rajasthan"), ["WORK"], []),
        ({"work_states": ["Haryana"]}, Person(), [], ["WORK"]),
        ({"skills": ["welder"]}, Person(skill="helper"), ["SKILL"], []),
        ({"asks": ["BANK"]}, Person(), [], ["BANK"]),
        ({"asks": ["BANK"]}, Person(answers={"BANK": True}), [], []),
        ({"asks": ["BANK"]}, Person(answers={"BANK": False}), ["BANK"], []),
        ({"asks": ["TAX"]}, Person(answers={"TAX": False}), [], []),  # "no" is what fits
        ({"asks": ["TAX"]}, Person(answers={"TAX": True}), ["TAX"], []),
        ({"max_age": 40, "asks": ["BANK"]}, Person(age=41), ["AGE"], ["BANK"]),
    ],
)
def test_rules(
    rules: dict[str, Any], person: Person, failed: list[str], unknown: list[str]
) -> None:
    result = match(rule(**rules), person)
    assert (result.failed, result.unknown) == (failed, unknown)


def test_age_changes_on_the_birthday() -> None:
    born = date(1976, 3, 10)
    assert age_on(born, date(2026, 3, 9)) == 49 and age_on(born, date(2026, 3, 10)) == 50
    leap = date(2000, 2, 29)
    assert age_on(leap, date(2026, 2, 28)) == 25 and age_on(leap, date(2026, 3, 1)) == 26


# --- what a worker sees


def test_nothing_unverified_reaches_a_worker(client: TestClient, small: Session) -> None:
    assert set(small.scalars(select(Scheme.status))) == {"UNVERIFIED"}
    login(client, "worker")
    page = client.get("/schemes")
    assert page.status_code == 200 and "Atal" not in page.text and "अटल" not in page.text
    assert client.get("/api/v1/schemes").json() == {"schemes": [], "questions": []}


def test_worker_answers_questions(client: TestClient, small: Session) -> None:
    verify_all(small)
    login(client, "worker")
    page = client.get("/schemes").text
    assert "वादा नहीं करते" in page and "अटल पेंशन योजना" in page  # Hindi is the default
    client.get("/lang/en")

    def results(answers: dict[str, str]) -> dict[str, str]:
        head = {"X-CSRF-Token": csrf(client)}
        body = {"answers": answers}
        found = client.post("/api/v1/schemes/match", json=body, headers=head)
        assert found.status_code == 200, found.text
        return {s["name_en"].split(" (")[0]: s["result"] for s in found.json()["schemes"]}

    before = results({})
    assert before["ESIC medical care"] == "MAY_BE_ELIGIBLE"
    assert before["Atal Pension Yojana"] == "UNKNOWN"
    assert before["Haryana Labour Welfare Fund"] == "DOES_NOT_FIT"  # works in Rajasthan
    assert results({"BANK": "yes", "TAX": "no"})["Atal Pension Yojana"] == "MAY_BE_ELIGIBLE"
    assert results({"BANK": "yes", "TAX": "yes"})["Atal Pension Yojana"] == "DOES_NOT_FIT"
    assert results({"BANK": "maybe", "X": "yes"})["Atal Pension Yojana"] == "UNKNOWN"

    def rows() -> dict[str, int]:
        tables = Base.metadata.sorted_tables
        return {t.name: small.scalar(select(func.count()).select_from(t)) or 0 for t in tables}

    before_rows = rows()
    small.commit()
    assert post(client, "/schemes", BANK="yes", TAX="yes") == 200
    assert rows() == before_rows  # the answers are kept nowhere


def test_unknown_facts_are_not_guessed(small: Session) -> None:
    verify_all(small)
    me = actor(small, "worker")
    small.execute(update(Worker).where(Worker.id == me.worker_id).values(date_of_birth=None))
    small.commit()
    found = service.matches(small, me, {"BANK": "yes", "TAX": "no"}, NOW)
    [pension] = [m for m in found.ask if m.scheme.name_en == "Atal Pension Yojana"]
    assert pension.unknown == ["AGE"]


# --- admins keep the rules


@pytest.mark.parametrize("role", ["hr", "owner", "payroll", "area_manager", "worker"])
def test_only_admins_manage(client: TestClient, small: Session, role: str) -> None:
    item = scheme(small, "Atal")
    login(client, role)
    for page in ("/admin/schemes", "/admin/schemes/new", f"/admin/schemes/{item.id}"):
        assert client.get(page).status_code == 403
    assert post(client, "/admin/schemes/new", **form()) == 403
    assert post(client, f"/admin/schemes/{item.id}", version=1, **form()) == 403
    assert post(client, f"/admin/schemes/{item.id}/verify", version=1, confirmed="yes") == 403
    assert post(client, f"/admin/schemes/{item.id}/stop") == 403
    if role != "worker":
        assert client.get("/schemes").status_code == 403
        assert client.get("/api/v1/schemes").status_code == 403
    small.refresh(item)
    assert item.status == "UNVERIFIED"


def test_check_change_and_check_again(client: TestClient, small: Session) -> None:
    login(client, "admin")
    many = {"work_states": ["Rajasthan"], "skills": ["helper", "welder"], "asks": ["BANK"]}
    assert post(client, "/admin/schemes/new", **form(min_age="20", **many)) == 303
    assert post(client, "/admin/schemes/new", **form(name_en="test scheme")) == 409
    item = scheme(small, "Test")
    assert item.papers_en == "One paper\nAnother paper" and item.skills == ["helper", "welder"]
    page = f"/admin/schemes/{item.id}"
    assert "Another paper" in client.get(page).text
    assert post(client, f"{page}/verify", version=1) == 400  # the box is not ticked
    assert post(client, f"{page}/verify", version=1, confirmed="yes") == 303
    small.refresh(item)
    assert item.status == "VERIFIED" and item.checked_at
    # Saving without a change keeps the check; any change takes it away.
    same = form(min_age="20", **many)
    assert post(client, page, version=1, **same) == 303
    small.refresh(item)
    assert (item.status, item.version) == ("VERIFIED", 1)
    assert post(client, page, version=1, **form(min_age="21", **many)) == 303
    small.refresh(item)
    assert (item.status, item.version) == ("UNVERIFIED", 2)
    assert post(client, f"{page}/verify", version=1, confirmed="yes") == 409  # saw the old one
    assert post(client, page, version=1, **form()) == 409
    assert post(client, f"{page}/verify", version=2, confirmed="yes") == 303
    assert post(client, f"{page}/stop") == 303
    small.refresh(item)
    assert item.status == "STOPPED"
    log = select(func.count()).where(
        AuditLog.entity == "scheme", AuditLog.entity_id == str(item.id)
    )
    assert small.scalar(log) == 5


def test_old_checks_are_counted(small: Session) -> None:
    admin = actor(small, "admin")
    total = len(service.everything(small, admin))
    assert service.count_to_check(small, admin, NOW) == total
    verify_all(small)
    assert service.count_to_check(small, admin, NOW) == 0
    assert service.count_to_check(small, admin, NOW + timedelta(days=181)) == total
    service.stop(small, admin, scheme(small, "Atal").id)
    assert service.count_to_check(small, admin, NOW + timedelta(days=181)) == total - 1
    assert service.count_to_check(small, actor(small, "area_manager"), NOW) == 0


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"name_hi": ""}, "scheme_text_needed"),
        ({"papers_en": " \n "}, "scheme_text_needed"),
        ({"source_url": "http://example.gov.in"}, "scheme_source_needed"),
        ({"source_url": "javascript:alert(1)"}, "scheme_source_needed"),
        ({"min_age": "40", "max_age": "18"}, "ages_invalid"),
        ({"max_age": "old"}, "ages_invalid"),
        ({"max_wage": "lots"}, "amount_invalid"),
        ({"home_states": ["Atlantis"]}, "request_failed"),
    ],
)
def test_wrong_input(changes: dict[str, Any], code: str) -> None:
    values = form(**changes)
    refused(code, service.parse, values, values)


def test_pages_in_both_languages(client: TestClient, small: Session) -> None:
    verify_all(small)
    login(client, "admin")
    pages = ("/admin/schemes", "/admin/schemes/new", f"/admin/schemes/{scheme(small, 'Atal').id}")
    for role, urls in (("admin", pages), ("worker", ("/schemes", "/"))):
        login(client, role)
        for lang in ("hi", "en"):
            client.get(f"/lang/{lang}")
            for url in urls:
                shown = client.get(url)
                assert shown.status_code == 200 and len(shown.content) < 200_000
                for key in ("scheme.", "rule.", "ask."):
                    assert f">{key}" not in shown.text
