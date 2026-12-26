from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app import jobs
from app.core.audit import AuditLog
from app.core.clock import IST, ist_date, utcnow
from app.core.permissions import Actor
from app.modules.allocation import service as allocation
from app.modules.allocation.models import Assignment
from app.modules.auth.models import Area
from app.modules.industries.models import Industry
from app.modules.insurance import service
from app.modules.insurance.models import InsurancePolicy
from app.modules.workers.models import Worker
from tests.conftest import MemorySms
from tests.helpers import login, post
from tests.test_attendance import actor, refused, user

DAY = timedelta(days=1)
NOW = utcnow()
TODAY = ist_date(NOW)
NOON = datetime(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=IST)


@pytest.fixture
def empty(small: Session) -> Session:
    small.execute(text("TRUNCATE insurance_policy CASCADE"))
    small.commit()
    return small


def form(left: int = 100, **changes: str) -> dict[str, str]:
    return {
        "covers": "COMPANY",
        "kind": "ACCIDENT",
        "insurer": "Test Insurer",
        "number": "TP/2026/77",
        "claim_phone": "1800 11 22 33",
        "valid_from": (TODAY - 200 * DAY).isoformat(),
        "valid_to": (TODAY + left * DAY).isoformat(),
        **changes,
    }


def own(code: str = "SAMPLE-W00001", left: int = 100, **changes: str) -> dict[str, str]:
    return form(left, covers="WORKER", worker_code=code, **changes)


def far_area(session: Session) -> tuple[Area, Industry, Worker]:
    area = Area(code="FAR", name="Far", state="Haryana")
    session.add(area)
    session.flush()
    industry = Industry(area_id=area.id, code="FAR-1", name="Far Works")
    worker = session.scalars(select(Worker).where(Worker.code == "SAMPLE-W00002")).one()
    worker.area_id = area.id
    session.add(industry)
    session.commit()
    return area, industry, worker


def covered(session: Session, who: Actor | None = None) -> set[str]:
    found = service.own_cover(session, who or actor(session, "worker"), NOW)
    return {view.policy.number for view in found}


# --- records


def test_add_correct_renew_stop(client: TestClient, empty: Session) -> None:
    login(client, "admin")
    start = empty.scalar(select(func.max(AuditLog.id)))
    assert post(client, "/insurance/new", **form(left=10)) == 303
    assert post(client, "/insurance/new", **form(left=10)) == 409  # a double tap
    policy = empty.scalars(select(InsurancePolicy)).one()
    page = f"/insurance/{policy.id}"
    assert "Everyone we employ" in client.get(page).text
    assert "Test Insurer" in client.get("/insurance").text
    assert client.get(f"{page}/edit").status_code == 200
    assert post(client, f"{page}/edit", **form(left=10, insurer="Right Insurer")) == 303
    assert post(client, f"{page}/edit", **form(left=-300)) == 400

    assert client.get(f"{page}/renew").status_code == 200
    late = form(left=375, valid_from=(TODAY + 11 * DAY).isoformat())
    assert post(client, f"{page}/renew", **form(left=9, number="N2")) == 400
    assert post(client, f"{page}/renew", **late) == 303
    assert post(client, f"{page}/renew", **late) == 409
    assert "Right Insurer" not in client.get("/insurance").text  # nothing left to do
    assert "Renewed" in client.get("/insurance?show=all").text
    new = empty.scalars(select(InsurancePolicy).where(InsurancePolicy.renews_id == policy.id)).one()
    assert post(client, f"/insurance/{new.id}/stop") == 303
    assert post(client, f"/insurance/{new.id}/edit", **late) == 409
    entries = empty.scalars(
        select(AuditLog.action)
        .where(AuditLog.entity == "insurance_policy", AuditLog.id > start)
        .order_by(AuditLog.id)
    ).all()
    assert entries == ["create", "update", "create", "update"]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"kind": "CAR"}, "policy_kind_needed"),
        ({"insurer": " "}, "insurer_needed"),
        ({"number": "<b>"}, "policy_number_invalid"),
        ({"number": "1234 5678 9012"}, "policy_number_aadhaar"),
        ({"number": "123456789012"}, "policy_number_aadhaar"),
        ({"claim_phone": "call me"}, "claim_phone_invalid"),
        ({"valid_to": ""}, "policy_dates_invalid"),
        ({"covers": ""}, "policy_covers_needed"),
        ({"covers": "INDUSTRY", "industry_id": "999"}, "policy_industry_needed"),
        ({"covers": "WORKER", "worker_code": "nobody"}, "policy_worker_unknown"),
    ],
)
def test_wrong_input(empty: Session, changes: dict[str, Any], code: str) -> None:
    refused(code, service.add, empty, actor(empty, "admin"), form(**changes))
    assert empty.scalar(select(func.count(InsurancePolicy.id))) == 0


# --- who sees what


def test_area_manager_keeps_to_the_area(client: TestClient, empty: Session) -> None:
    _, industry, worker = far_area(empty)
    admin, manager = actor(empty, "admin"), actor(empty, "area_manager")
    far = form(covers="INDUSTRY", industry_id=str(industry.id), number="FAR-1")
    refused("policy_industry_needed", service.add, empty, manager, far)
    refused("policy_worker_unknown", service.add, empty, manager, own(worker.code))
    refused("policy_covers_needed", service.add, empty, manager, form())
    away = [service.add(empty, admin, far), service.add(empty, admin, own(worker.code))]
    everyone = service.add(empty, admin, form(number="ALL-1", left=5))
    mine = service.add(empty, manager, own(number="MINE-1", left=5))
    login(client, "area_manager")
    seen = client.get("/insurance?show=all").text
    assert "Everyone we employ" in seen and "Far Works" not in seen
    assert worker.full_name not in client.get(f"/insurance?show=all&q={worker.code}").text
    for policy in away:
        assert client.get(f"/insurance/{policy.id}").status_code == 404
        assert client.get(f"/api/v1/insurance/{policy.id}").status_code == 404
        assert post(client, f"/insurance/{policy.id}/stop") == 404
        assert post(client, f"/insurance/{policy.id}/edit", **form()) == 404
        assert post(client, f"/insurance/{policy.id}/renew", **form()) == 404
    # A policy for everyone can be read but not changed.
    assert client.get(f"/insurance/{everyone.id}").status_code == 200
    assert client.get(f"/insurance/{everyone.id}/edit").status_code == 403
    assert post(client, f"/insurance/{everyone.id}/stop") == 403
    assert client.get(f"/insurance/{mine.id}/edit").status_code == 200
    assert {p["id"] for p in client.get("/api/v1/insurance").json()} == {everyone.id, mine.id}
    assert service.count_ending(empty, manager, NOW) == 2


@pytest.mark.parametrize("role", ["hr", "owner", "payroll", "worker"])
def test_other_roles_cannot_manage(client: TestClient, small: Session, role: str) -> None:
    policy = small.scalars(select(InsurancePolicy.id)).first()
    login(client, role)
    if role != "worker":
        assert client.get("/insurance").status_code == 403
        assert client.get("/api/v1/insurance").status_code == 403
    assert client.get("/insurance/new").status_code == 403
    assert post(client, "/insurance/new", **form()) == 403
    assert client.get(f"/insurance/{policy}").status_code == 403
    assert post(client, f"/insurance/{policy}/stop") == 403
    assert service.count_ending(small, actor(small, role), NOW) == 0


def test_worker_sees_only_valid_cover_of_their_own(client: TestClient, empty: Session) -> None:
    admin, me = actor(empty, "admin"), actor(empty, "worker")
    assert me.worker_id
    job = allocation.works_at(empty, me.worker_id, TODAY)
    others = empty.scalars(select(Industry.id).where(Industry.id != job).limit(1)).one()
    for values in (
        form(number="ALL-1"),
        form(number="JOB-1", covers="INDUSTRY", industry_id=str(job)),
        form(number="ELSE-1", covers="INDUSTRY", industry_id=str(others)),
        own(number="OWN-1", left=0),  # the last day still counts
        own(number="OVER-1", left=-1),
        own(number="LATER-1", valid_from=(TODAY + DAY).isoformat()),
        own("SAMPLE-W00002", number="OTHER-1"),
    ):
        service.add(empty, admin, values)
    stopped = service.add(empty, admin, own(number="STOP-1"))
    service.stop(empty, admin, stopped.id)
    assert covered(empty) == {"ALL-1", "JOB-1", "OWN-1"}
    login(client, "worker")
    page = client.get("/insurance").text
    assert "OWN-1" in page and "tel:1800112233" in page and "OTHER-1" not in page
    found = client.get("/api/v1/insurance").json()
    assert {p["number"] for p in found} == {"ALL-1", "JOB-1", "OWN-1"}
    # Without a job, only what is in their own name.
    empty.execute(
        update(Assignment)
        .where(Assignment.worker_id == me.worker_id)
        .values(start_date=TODAY - 9 * DAY, end_date=TODAY - DAY)
    )
    empty.commit()
    assert covered(empty) == {"OWN-1"}


# --- alerts


def test_alerts_once_at_30_and_7_days(empty: Session, sms: MemorySms) -> None:
    admin, manager = user(empty, "admin"), user(empty, "area_manager")
    boss = actor(empty, "admin")
    _, _, worker = far_area(empty)
    service.add(empty, boss, own(number="A-1", left=31))
    service.add(empty, boss, own(number="A-2", left=31))
    service.add(empty, boss, form(number="ALL-1", left=31))
    service.add(empty, boss, own(worker.code, number="FAR-1", left=31))
    assert service.due_alerts(empty, NOON) == []
    night = NOON.replace(hour=3) + DAY
    assert service.due_alerts(empty, night) == []
    first = service.due_alerts(empty, NOON + DAY)
    # One message each, and the area manager is not told about the other area or "everyone".
    assert first == sorted([(admin.id, 30, 4), (manager.id, 30, 2)])
    assert service.due_alerts(empty, NOON + 2 * DAY) == []
    renewed = empty.scalars(select(InsurancePolicy).where(InsurancePolicy.number == "A-1")).one()
    next_year = own(number="A-1", left=396, valid_from=(TODAY + 32 * DAY).isoformat())
    service.renew(empty, boss, renewed.id, next_year)
    last = service.due_alerts(empty, NOON + 26 * DAY)
    assert last == sorted([(admin.id, 7, 3), (manager.id, 7, 1)])
    assert service.due_alerts(empty, NOON + 27 * DAY) == []
    jobs.notify_insurance.fn(manager.id, 7, 1)
    [(phone, message)] = sms.sent
    assert phone == manager.phone and message.endswith("Policies: 1") and "A-2" not in message


def test_late_start_sends_only_the_last_alert(empty: Session) -> None:
    boss = actor(empty, "admin")
    policy = service.add(empty, boss, form(left=3))
    assert service.due_alerts(empty, NOON) == [(boss.user_id, 7, 1)]
    service.change(empty, boss, policy.id, form(left=25))  # the date was wrong
    assert service.due_alerts(empty, NOON) == [(boss.user_id, 30, 1)]
    service.stop(empty, boss, policy.id)
    assert service.due_alerts(empty, NOON + 20 * DAY) == []


def test_pages_in_both_languages(client: TestClient, small: Session) -> None:
    login(client, "admin")
    assert ">2</span>" in client.get("/").text
    policy = small.scalars(select(InsurancePolicy.id)).first()
    for lang in ("hi", "en"):
        client.get(f"/lang/{lang}")
        for page in ("/insurance", "/insurance?show=all", "/insurance/new", f"/insurance/{policy}"):
            shown = client.get(page)
            assert shown.status_code == 200 and "ins." not in shown.text
    assert 'value="SAMPLE-W00001"' in client.get("/insurance/new?worker=SAMPLE-W00001").text
