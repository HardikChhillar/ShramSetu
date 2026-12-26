import json
import re
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app import jobs
from app.core.audit import AuditLog
from app.core.clock import utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.modules.auth.models import Area, User, UserArea
from app.modules.industries.models import Industry
from app.modules.tickets import repository, service
from app.modules.tickets.models import ALL_CATEGORIES, CATEGORIES, EVENTS, Ticket, TicketEvent
from app.modules.workers.models import Worker
from tests.conftest import MemorySms
from tests.helpers import PHONES, csrf, jpeg, login, post

API = "/api/v1/tickets"


def form(**changes: Any) -> dict[str, Any]:
    base = {"kind": "WORK", "category": "WAGES", "details": "Two days missing"}
    return {**base, "client_key": str(uuid.uuid4()), **changes}


def raise_one(client: TestClient, photo: bytes | None = None, **changes: Any) -> int:
    files = {"photo": ("p.jpg", photo, "image/jpeg")} if photo else None
    headers = {"x-csrf-token": csrf(client)}
    response = client.post(API, data=form(**changes), files=files, headers=headers)
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def act(client: TestClient, ticket_id: int, action: str, **data: Any) -> int:
    return post(client, f"/tickets/{ticket_id}", action=action, **data)


def ticket(session: Session, ticket_id: int) -> Ticket:
    session.expire_all()
    return session.get_one(Ticket, ticket_id)


def user(session: Session, role: str) -> User:
    return session.scalars(select(User).where(User.phone == PHONES[role])).one()


def kinds(session: Session, ticket_id: int) -> list[str]:
    query = select(TicketEvent.kind).where(TicketEvent.ticket_id == ticket_id)
    return list(session.scalars(query.order_by(TicketEvent.id)))


@pytest.fixture
def worker(client: TestClient) -> TestClient:
    login(client, "worker")
    return client


def test_the_whole_life_of_a_ticket(worker: TestClient, small: Session, sms: MemorySms) -> None:
    client = worker
    number = raise_one(client, jpeg())
    made = ticket(small, number)
    assert made.status == "OPEN" and not made.private and made.industry_id is not None
    assert made.due_at - made.created_at == timedelta(hours=48)
    assert "Two days missing" in client.get(f"/tickets/{number}").text
    assert act(client, number, "solved") == 409
    assert act(client, number, "take") == 403

    login(client, "area_manager")
    assert act(client, number, "start") == 409  # not taken yet
    assert act(client, number, "resolve", text="Done") == 409
    assert act(client, number, "take") == act(client, number, "take") == 303
    assert act(client, number, "comment", text="Check with payroll", staff_only="true") == 303
    assert act(client, number, "comment", text="We are looking") == 303
    assert act(client, number, "start") == 303
    assert act(client, number, "resolve", text=" ") == 400
    sms.sent.clear()
    assert act(client, number, "resolve", text="Added to next pay") == 303
    [(phone, message)] = sms.sent
    assert phone == PHONES["worker"] and f"#{number}" in message and "pay" not in message

    login(client, "worker")
    page = client.get(f"/tickets/{number}").text
    assert "Added to next pay" in page and "We are looking" in page
    assert "Check with payroll" not in page and "Demo Area Manager" not in page
    assert act(client, number, "reopen", text="Still missing") == 303
    again = ticket(small, number)
    assert (again.status, again.assigned_to, again.reopened) == ("OPEN", None, 1)

    login(client, "area_manager")
    for action in ("take", "start"):
        assert act(client, number, action) == 303
    assert act(client, number, "resolve", text="Paid") == 303
    login(client, "worker")
    assert act(client, number, "solved") == 303
    assert act(client, number, "comment", text="Hello") == 409
    assert ticket(small, number).status == "CLOSED"
    assert kinds(small, number) == [
        *("CREATED", "ASSIGNED", "COMMENT", "COMMENT", "STARTED", "RESOLVED"),
        *("REOPENED", "ASSIGNED", "STARTED", "RESOLVED", "CLOSED"),
    ]


def test_sending_twice_makes_one_ticket(worker: TestClient, small: Session) -> None:
    before = small.scalar(select(func.count(Ticket.id))) or 0
    key = str(uuid.uuid4())
    first = raise_one(worker, client_key=key)
    assert raise_one(worker, client_key=key) == first
    assert post(worker, "/tickets/new", **form(client_key=key)) == 303
    assert small.scalar(select(func.count(Ticket.id))) == before + 1


def test_two_identical_requests_at_the_same_moment(
    worker: TestClient, small: Session, files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both pass the first check; the database lets one through and the other finds it."""
    key = str(uuid.uuid4())
    first = raise_one(worker, client_key=key)
    real, calls = repository.by_client_key, []

    def blind_once(*args: Any) -> Ticket | None:
        calls.append(1)
        return None if len(calls) == 1 else real(*args)

    monkeypatch.setattr(repository, "by_client_key", blind_once)
    assert raise_one(worker, jpeg(), client_key=key) == first
    assert not list(files.rglob("*.jpg"))  # the second copy of the photo is removed


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"category": "ROOM"}, "category_needed"),
        ({"kind": "HOME"}, "category_needed"),
        ({"category": "OTHER", "details": " "}, "ticket_empty"),
        ({"client_key": "x"}, "request_failed"),
    ],
)
def test_bad_tickets(worker: TestClient, changes: dict[str, str], code: str) -> None:
    headers = {"x-csrf-token": csrf(worker)}
    response = worker.post(API, data=form(**changes), headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (400, code)


def test_daily_limit_and_aadhaar(worker: TestClient, small: Session) -> None:
    number = raise_one(worker, details="My Aadhaar is 2345 2345 2345 ok")
    assert ticket(small, number).details == "My Aadhaar is [number removed] ok"
    for _ in range(10):
        response = worker.post(API, data=form(), headers={"x-csrf-token": csrf(worker)})
    assert response.status_code == 429


@pytest.mark.parametrize(
    "changes",
    [{"category": "SAFETY"}, {"category": "HARASSMENT", "kind": "STAY"}, {"about_staff": "true"}],
)
def test_private_tickets_go_only_to_admin(
    worker: TestClient, small: Session, sms: MemorySms, changes: dict[str, str]
) -> None:
    client = worker
    sms.sent.clear()
    number = raise_one(client, jpeg(), details="Secret words", **changes)
    made = ticket(small, number)
    assert made.private and made.due_at - made.created_at == timedelta(hours=4)
    [(phone, message)] = sms.sent  # told at once, without the subject
    assert phone == PHONES["admin"] and "Secret" not in message
    for role in ("area_manager", "hr", "owner", "payroll"):
        login(client, role)
        assert client.get(f"{API}/{number}").status_code == 404
        assert client.get(f"/tickets/{number}").status_code == 404
        assert "Secret words" not in client.get("/tickets").text
        assert act(client, number, "comment", text="x") == 404
        assert act(client, number, "take") in (403, 404)
    login(client, "admin")
    assert "Secret words" in client.get(f"/tickets/{number}").text
    assert act(client, number, "share") == 409
    manager = user(small, "area_manager")
    assert act(client, number, "assign", user_id=manager.id) == 400
    assert act(client, number, "take") == 303
    assert "Secret" not in str([a.changes for a in small.scalars(select(AuditLog))])


def test_an_admin_cannot_see_a_ticket_about_them(
    worker: TestClient, small: Session, sms: MemorySms
) -> None:
    client = worker
    second = User(phone="+919666666666", full_name="Second Admin", role="admin")
    small.add(second)
    small.commit()
    number = raise_one(client, details="About the first admin", about_staff="true")
    first = user(small, "admin")
    login(client, "admin")
    assert act(client, number, "take") == 303
    assert act(client, number, "about", user_id=first.id) == 409  # not by themselves

    login(client, "", phone=second.phone)
    assert act(client, number, "about", user_id=first.id) == 303
    held = ticket(small, number)
    assert (held.status, held.assigned_to) == ("OPEN", None)
    assert act(client, number, "assign", user_id=first.id) == 400

    login(client, "admin")
    assert client.get(f"/tickets/{number}").status_code == 404
    assert "About the first admin" not in client.get("/tickets").text
    assert act(client, number, "take") == 404
    sms.sent.clear()
    service.notify(small, number, "OVERDUE", sms)
    assert [phone for phone, _ in sms.sent] == [second.phone]


def test_hr_sees_only_what_staff_share(worker: TestClient, small: Session) -> None:
    client = worker
    number = raise_one(client, jpeg(), category="WORKPLACE", details="No clean water")
    made = ticket(small, number)
    hr = user(small, "hr")
    assert made.industry_id == hr.industry_id
    login(client, "hr")
    assert client.get(f"/tickets/{number}").status_code == 404
    login(client, "area_manager")
    assert act(client, number, "share") == 303
    assert act(client, number, "comment", text="Internal note", staff_only="true") == 303

    login(client, "hr")
    name = small.get_one(Worker, made.worker_id).full_name
    for page in (client.get(f"/tickets/{number}").text, client.get("/tickets").text):
        assert "No clean water" in page
        assert name not in page and "SAMPLE-W" not in page and "/files/" not in page
    assert "Internal note" not in client.get(f"/tickets/{number}").text
    assert act(client, number, "comment", text="Filter changed") == 303
    for action in ("take", "start", "resolve", "share", "private", "about"):
        assert act(client, number, action, text="x", user_id=1) == 403, action

    login(client, "worker")
    assert "Filter changed" not in client.get(f"/tickets/{number}").text
    login(client, "area_manager")
    assert "Filter changed" in client.get(f"/tickets/{number}").text
    assert act(client, number, "unshare") == 303
    login(client, "hr")
    assert client.get(f"/tickets/{number}").status_code == 404

    other = small.scalars(select(Industry.id).where(Industry.id != hr.industry_id)).first()
    made = ticket(small, number)
    made.shared, made.industry_id = True, other
    small.commit()
    assert client.get(f"/tickets/{number}").status_code == 404


def test_manager_hands_over_a_sensitive_ticket(worker: TestClient, small: Session) -> None:
    client = worker
    number = raise_one(client, category="WORKPLACE", details="The supervisor threatens us")
    login(client, "area_manager")
    assert act(client, number, "take") == act(client, number, "share") == 303
    assert act(client, number, "private") == 303
    moved = ticket(small, number)
    assert moved.private and not moved.shared and moved.status == "OPEN"
    assert moved.due_at - moved.created_at < timedelta(hours=5)
    assert client.get(f"/tickets/{number}").status_code == 404


def test_other_areas_and_other_workers(worker: TestClient, small: Session) -> None:
    client = worker
    number = raise_one(client, jpeg())
    area = Area(code="BAWAL", name="Bawal", state="Haryana")
    rival = User(phone="+919555555555", full_name="Other Manager", role="area_manager")
    colleague = small.scalars(select(Worker).where(Worker.code == "SAMPLE-W00002")).one()
    peer = User(phone="+919777777777", full_name="Peer", role="worker", worker_id=colleague.id)
    small.add_all([area, rival, peer])
    small.flush()
    small.add(UserArea(user_id=rival.id, area_id=area.id))
    small.commit()
    for phone in (rival.phone, peer.phone):
        login(client, "", phone=phone)
        assert client.get(f"/tickets/{number}").status_code == 404
        assert client.get(f"{API}/{number}").status_code == 404
        assert client.get(API).json() == []
        assert act(client, number, "comment", text="x") == 404
    assert act(client, number, "reopen") == 404  # the peer, also a worker
    login(client, "", phone=rival.phone)
    assert client.get(f"/tickets/new?kind=WORK&worker={colleague.id}").status_code == 404
    assert post(client, f"/tickets/new?worker={colleague.id}", **form()) == 404
    login(client, "admin")
    assert act(client, number, "assign", user_id=rival.id) == 400  # wrong area


def test_staff_raise_a_ticket_for_a_worker(client: TestClient, small: Session) -> None:
    someone = small.scalars(select(Worker).where(Worker.code == "SAMPLE-W00003")).one()
    login(client, "area_manager")
    url = f"/tickets/new?worker={someone.id}"
    assert client.get(f"{url}&kind=STAY").status_code == 200
    assert post(client, url, **form(kind="STAY", category="ROOM")) == 303
    newest = small.scalars(select(Ticket).order_by(Ticket.id.desc()).limit(1)).one()
    assert newest.worker_id == someone.id and newest.created_by == user(small, "area_manager").id
    data = {"csrf_token": csrf(client), **form(category="HARASSMENT")}
    sent = client.post(url, data=data)
    assert sent.status_code == 200 and sent.url.path == "/tickets"
    for role in ("hr", "owner", "payroll"):
        login(client, role)
        assert post(client, url, **form()) == 403


def test_deadline_passes(worker: TestClient, small: Session, sms: MemorySms) -> None:
    number = raise_one(worker)
    due = ticket(small, number).due_at
    small.execute(text("UPDATE ticket SET escalated_at = now() WHERE id <> :id"), {"id": number})
    small.commit()
    assert service.escalate_overdue(small, due - timedelta(seconds=1)) == []
    assert service.escalate_overdue(small, due) == [number]
    assert service.escalate_overdue(small, due + timedelta(hours=1)) == []  # told once
    made = ticket(small, number)
    made.escalated_at, made.due_at = None, utcnow()
    small.commit()
    sms.sent.clear()
    jobs.ticket_deadlines.fn()
    assert [phone for phone, _ in sms.sent] == [PHONES["admin"]]
    login(worker, "admin")
    assert "Overdue" in worker.get(f"/tickets/{number}").text


def test_seven_days_to_reopen(worker: TestClient, small: Session) -> None:
    number = raise_one(worker)
    owner = user(small, "worker")
    me = Actor(owner.id, "W", "worker", worker_id=owner.worker_id)
    made = ticket(small, number)
    answered = utcnow()
    made.status, made.assigned_to = "RESOLVED", user(small, "admin").id
    made.resolved_at = answered
    small.commit()
    week = timedelta(days=7)
    service.close_old(small, answered + week - timedelta(seconds=1))
    assert ticket(small, number).status == "RESOLVED"
    service.close_old(small, answered + week)
    assert ticket(small, number).status == "CLOSED"
    with pytest.raises(AppError, match="reopen_too_late"):
        service.reopen(small, me, number, "", answered + week + timedelta(seconds=1))
    small.rollback()
    service.reopen(small, me, number, "", answered + week)
    assert ticket(small, number).status == "OPEN"


def test_database_guards(worker: TestClient, small: Session) -> None:
    number = raise_one(worker, category="SAFETY")
    for statement in ("private = false", "shared = true", "status = 'ASSIGNED'"):
        with pytest.raises(IntegrityError):
            small.execute(text(f"UPDATE ticket SET {statement} WHERE id = {number}"))  # noqa: S608
        small.rollback()
    for statement in ("UPDATE ticket_event SET text = 'x'", "DELETE FROM ticket_event"):
        with pytest.raises(DBAPIError, match="append-only"):
            small.execute(text(statement))
        small.rollback()


def test_deadline_settings(client: TestClient, small: Session) -> None:
    login(client, "admin")
    page = client.get("/admin/deadlines").text
    hours = dict(re.findall(r'name="(\w+)" type="number"[^>]*value="(\d+)"', page))
    assert hours == {
        **{"WAGES": "48", "ATTENDANCE": "72", "WORKPLACE": "72", "SAFETY": "4"},
        **{"HARASSMENT": "4", "OTHER": "72", "ROOM": "24", "WATER": "24"},
    }
    assert post(client, "/admin/deadlines", **{**hours, "WAGES": "0"}) == 400
    assert post(client, "/admin/deadlines", **{**hours, "WAGES": "24"}) == 303
    try:
        login(client, "worker")
        made = ticket(small, raise_one(client))
        assert made.due_at - made.created_at == timedelta(hours=24)
        assert post(client, "/admin/deadlines", **hours) == 403
    finally:
        login(client, "admin")
        assert post(client, "/admin/deadlines", **hours) == 303


def test_every_choice_has_a_name_and_a_picture() -> None:
    names = json.loads(Path("app/locales/en.json").read_text())
    icons = Path("app/web/static/icons.svg").read_text()
    for category in ALL_CATEGORIES:
        assert f"cat.{category}" in names and f'id="{category}"' in icons
        assert all(f"say.{category}.{n}" in names for n in range(1, 5))
    for event in EVENTS:
        assert f"ev.{event}" in names


def test_a_worker_picks_a_problem_and_taps_a_sentence(worker: TestClient) -> None:
    worker.get("/lang/hi")
    start = worker.get("/tickets/new").text
    for kind, choices in CATEGORIES.items():
        for category in choices:
            url = f"/tickets/new?kind={kind}&category={category}"
            assert url.replace("&", "&amp;") in start
            page = worker.get(url).text
            assert f'name="category" value="{category}"' in page and "say." not in page
            assert ("tel:112" in page) == (category in ("SAFETY", "HARASSMENT"))
    assert "वेतन नहीं मिला" in worker.get("/tickets/new?kind=WORK&category=WAGES").text
    worker.get("/lang/en")
    assert "I have not been paid" in worker.get("/tickets/new?kind=WORK&category=WAGES").text
    # An unknown or misplaced choice goes back to the first step.
    for wrong in ("kind=WORK&category=ROOM", "kind=X&category=WAGES", "kind=WORK"):
        assert 'id="ticket-form"' not in worker.get(f"/tickets/new?{wrong}").text
