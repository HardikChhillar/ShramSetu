"""No area, industry or worker can reach another's data, by page, API or changed id."""

from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import ist_date, shift_window, utcnow
from app.core.permissions import ROLES
from app.modules.attendance.models import RosterEntry, Shift
from app.modules.auth.models import Area, Breach, DataRequest, User
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from tests.helpers import PHONES, csrf, login, post

ADMIN_PAGES = [
    "users",
    "users/new",
    "users/1",
    "areas",
    "requests",
    "breaches",
    "audit",
    "imports",
    "industries",
    "deadlines",
    "compliance",
    "wages",
]


@pytest.fixture
def elsewhere(small: Session) -> RosterEntry:
    """One person on one shift in a second area, planned for later so that they can be moved."""
    area = Area(code="BAWAL", name="Bawal", state="Haryana")
    small.add(area)
    small.flush()
    industry = Industry(area_id=area.id, code="OTHER", name="Other Works")
    worker = Worker(
        area_id=area.id,
        code="W-OTHER",
        full_name="Other Person",
        skill="helper",
        home_state="Goa",
        date_of_birth=date(1990, 1, 1),
    )
    small.add_all([industry, worker])
    small.flush()
    shifts = [
        Shift(
            area_id=area.id,
            industry_id=industry.id,
            code=code,
            start_time=time(23, 58),
            end_time=time(6 + n),
        )
        for n, code in enumerate("AB")
    ]
    small.add_all(shifts)
    small.flush()
    today = ist_date(utcnow())
    starts_at, ends_at = shift_window(today, time(23, 58), time(6))
    entry = RosterEntry(
        area_id=area.id,
        worker_id=worker.id,
        shift_id=shifts[0].id,
        work_date=today,
        starts_at=starts_at,
        ends_at=ends_at,
    )
    small.add(entry)
    small.commit()
    return entry


def move(client: TestClient, roster_id: int, shift_id: int) -> int:
    response = client.post(
        f"/api/v1/roster/{roster_id}/move",
        json={"shift_id": shift_id},
        headers={"x-csrf-token": csrf(client)},
    )
    return int(response.status_code)


def test_manager_sees_only_assigned_areas(
    client: TestClient, small: Session, elsewhere: RosterEntry
) -> None:
    url = f"/api/v1/shifts/{elsewhere.shift_id}/{elsewhere.work_date}"
    other_shift = elsewhere.shift_id + 1
    login(client, "area_manager")
    board = client.get("/api/v1/shifts/live").json()
    assert len(board["shifts"]) == 48
    assert "Other Works" not in client.get("/shifts").text
    assert client.get(url).status_code == 404
    assert client.get(url.removeprefix("/api/v1")).status_code == 404
    assert move(client, elsewhere.id, other_shift) == 404
    small.refresh(elsewhere)
    assert elsewhere.moved_at is None

    login(client, "admin")
    assert client.get(url).json()["people"][0]["name"] == "Other Person"
    assert move(client, elsewhere.id, other_shift) == 204


def test_new_area_takes_effect_at_once(
    client: TestClient, small: Session, elsewhere: RosterEntry
) -> None:
    manager = small.scalars(select(User).where(User.role == "area_manager")).one()
    login(client, "area_manager")
    manager_cookies = dict(client.cookies)
    login(client, "admin")
    form = {
        "phone": manager.phone,
        "full_name": manager.full_name,
        "role": "area_manager",
        "area_ids": [elsewhere.area_id],
        "is_active": "true",
    }
    assert post(client, f"/admin/users/{manager.id}", **form) == 303
    client.cookies.clear()
    client.cookies.update(manager_cookies)
    board = client.get("/api/v1/shifts/live").json()
    assert {s["industry"] for s in board["shifts"]} == {"Other Works"}


def test_hr_sees_only_their_industry_and_cannot_move(client: TestClient, small: Session) -> None:
    hr = small.scalars(select(User).where(User.role == "hr")).one()
    login(client, "hr")
    board = client.get("/api/v1/shifts/live").json()
    assert {s["industry_id"] for s in board["shifts"]} == {hr.industry_id}
    other = small.scalars(select(Shift).where(Shift.industry_id != hr.industry_id)).first()
    assert other is not None
    filtered = client.get("/api/v1/shifts/live", params={"industry_id": other.industry_id})
    assert filtered.json()["shifts"] == []
    assert client.get(f"/api/v1/shifts/{other.id}/{ist_date(utcnow())}").status_code == 404
    own = small.scalars(
        select(RosterEntry)
        .join(Shift, Shift.id == RosterEntry.shift_id)
        .where(Shift.industry_id == hr.industry_id)
    ).first()
    assert own is not None
    people = client.get(f"/api/v1/shifts/{own.shift_id}/{own.work_date}").json()
    assert people["people"] and not any(p["can_move"] for p in people["people"])
    assert move(client, own.id, own.shift_id + 1) == 403


@pytest.mark.parametrize("role", ["worker", "owner", "payroll"])
def test_other_roles_cannot_open_the_board(client: TestClient, small: Session, role: str) -> None:
    login(client, role)
    entry = small.scalars(select(RosterEntry).limit(1)).one()
    assert client.get("/shifts").status_code == 403
    assert client.get("/api/v1/shifts/live").status_code == 403
    assert client.get(f"/api/v1/shifts/{entry.shift_id}/{entry.work_date}").status_code == 403
    assert move(client, entry.id, entry.shift_id) == 403


def test_worker_sees_only_their_own_shifts(client: TestClient, small: Session) -> None:
    user = small.scalars(select(User).where(User.role == "worker")).one()
    login(client, "worker")
    dates = [s["work_date"] for s in client.get("/api/v1/shifts/mine").json()]
    expected = small.scalars(
        select(RosterEntry.work_date)
        .where(RosterEntry.worker_id == user.worker_id, RosterEntry.ends_at > utcnow())
        .order_by(RosterEntry.starts_at)
    )
    assert dates == [d.isoformat() for d in expected]
    login(client, "owner")
    assert client.get("/api/v1/shifts/mine").json() == []


@pytest.mark.parametrize("role", [r for r in ROLES if r != "admin"])
def test_admin_pages_are_admin_only(client: TestClient, small: Session, role: str) -> None:
    login(client, role)
    for page in ADMIN_PAGES:
        assert client.get(f"/admin/{page}").status_code == 403, page
    target = small.scalars(select(User).where(User.role == "admin")).one()
    user = {"phone": "9222222222", "full_name": "Bad Actor", "role": "admin", "is_active": "true"}
    assert post(client, "/admin/users/new", **user) == 403
    assert post(client, f"/admin/users/{target.id}", **user) == 403
    assert post(client, "/admin/areas", code="X1", name="Xx", state="Haryana") == 403
    assert post(client, "/admin/breaches", found_on="2026-12-25", description="x") == 403
    assert post(client, "/admin/breaches/1/informed", who="board") == 403
    assert post(client, "/admin/requests/1", status="DONE", reply="x") == 403
    assert small.scalar(select(Area.id).where(Area.code == "X1")) is None


def test_admin_pages_open(client: TestClient) -> None:
    login(client, "admin")
    for lang in ("en", "hi"):
        client.get(f"/lang/{lang}")
        for page in ["/", "/me", *(f"/admin/{p}" for p in ADMIN_PAGES)]:
            response = client.get(page)
            assert response.status_code == 200, page
            assert len(response.content) < 200_000


def test_user_rules(client: TestClient, small: Session) -> None:
    login(client, "admin")
    me = small.scalars(select(User).where(User.role == "admin")).one()

    def save(path: str, **changes: object) -> int:
        base = {"phone": "9333333333", "full_name": "New Person", "is_active": "true"}
        return post(client, f"/admin/users/{path}", **{**base, **changes})

    assert save("new", role="area_manager") == 400
    assert save("new", role="area_manager", area_ids=[99999]) == 400
    assert save("new", role="hr") == 400
    assert save("new", role="worker") == 400
    assert save("new", role="owner", phone=PHONES["hr"]) == 400
    assert save("new", role="owner", phone="123") == 400
    assert save(str(me.id), role="owner") == 400
    assert save(str(me.id), role="admin", is_active="") == 400
    assert save("99999", role="owner") == 404
    assert save("new", role="owner") == 303
    created = small.scalars(select(User).where(User.phone == "+919333333333")).one()
    entry = small.scalars(
        select(AuditLog).where(
            AuditLog.entity == "user_account", AuditLog.entity_id == str(created.id)
        )
    ).one()
    assert entry.actor_user_id == me.id and entry.action == "create"


def test_blocking_from_the_admin_page_logs_the_user_out(client: TestClient, small: Session) -> None:
    owner = small.scalars(select(User).where(User.role == "owner")).one()
    login(client, "owner")
    cookies = dict(client.cookies)
    login(client, "admin")
    form = {"phone": owner.phone, "full_name": owner.full_name, "role": "owner"}
    assert post(client, f"/admin/users/{owner.id}", **form) == 303
    assert post(client, f"/admin/users/{owner.id}", **form, is_active="true") == 303
    client.cookies.clear()
    client.cookies.update(cookies)
    assert client.get("/api/v1/me").status_code == 401  # stays out even after unblocking


def test_data_requests(client: TestClient, small: Session) -> None:
    login(client, "worker")
    assert post(client, "/me", kind="CORRECTION") == 400
    assert post(client, "/me", kind="NONSENSE") == 400
    assert post(client, "/me", kind="CORRECTION", details="My name is wrong") == 303
    assert post(client, "/me", kind="CORRECTION", details="Again") == 409
    login(client, "owner")
    assert "My name is wrong" not in client.get("/me").text
    login(client, "admin")
    item = small.scalars(select(DataRequest)).one()
    assert "My name is wrong" in client.get("/admin/requests").text
    assert post(client, f"/admin/requests/{item.id}", status="DONE", reply=" ") == 400
    assert post(client, f"/admin/requests/{item.id}", status="DONE", reply="Fixed") == 303
    assert post(client, f"/admin/requests/{item.id}", status="REFUSED", reply="No") == 409


def test_breach_log(client: TestClient, small: Session) -> None:
    login(client, "admin")
    form = {"found_on": "2026-12-25", "description": "Lost laptop", "people": "12"}
    assert post(client, "/admin/breaches", **form) == 303
    breach = small.scalars(select(Breach)).one()
    assert post(client, f"/admin/breaches/{breach.id}/informed", who="board") == 303
    small.refresh(breach)
    assert breach.board_informed_at is not None and breach.people_informed_at is None
