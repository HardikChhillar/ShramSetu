import threading
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import ist_date, utcnow
from app.core.db import get_engine
from app.core.errors import AppError
from app.core.permissions import Actor
from app.modules.auth.models import Area, User, UserArea
from app.modules.housing import listing, service
from app.modules.housing.models import Bed, Property, PropertyPhoto, Room, Stay
from app.modules.payroll.models import Payslip
from app.modules.tickets.models import Ticket
from app.modules.workers.models import Worker
from tests.conftest import MemorySms
from tests.helpers import PHONES, csrf, jpeg, login, post
from tests.test_attendance import actor, refused, user
from tests.test_imports import admin, as_csv, rows, upload  # noqa: F401
from tests.test_tickets import form as ticket_form

D = Decimal
TODAY = ist_date(utcnow())
DAY = timedelta(days=1)


@pytest.fixture
def empty(small: Session) -> Session:
    """The sample properties with nobody in them."""
    small.execute(text("TRUNCATE stay CASCADE"))
    small.commit()
    return small


def place(session: Session, name: str = "Shanti") -> Property:
    return session.scalars(select(Property).where(Property.name.startswith(name))).one()


def room(session: Session, name: str = "Room 1") -> Room:
    return session.scalars(select(Room).where(Room.name == name)).one()


def as_worker(session: Session, offset: int = 0) -> Actor:
    """The demo worker, or one of the next ones."""
    me = actor(session, "worker")
    assert me.worker_id
    return Actor(me.user_id, "x", "worker", worker_id=me.worker_id + offset)


def asked(session: Session, offset: int = 0, name: str = "Room 1", days: int = 0) -> Stay:
    who, day = as_worker(session, offset), TODAY + days * DAY
    return service.request(session, who, room(session, name).id, day, utcnow())[0]


def moved_in(session: Session, offset: int = 0, name: str = "Room 1") -> Stay:
    stay, owner = asked(session, offset, name), actor(session, "owner")
    service.confirm(session, owner, stay.id, None, utcnow())
    service.arrive(session, owner, stay.id, utcnow())
    return stay


def stranger(session: Session) -> Actor:
    """Another owner in the same area."""
    other = User(phone="+919811111111", full_name="Other Owner", role="owner")
    session.add(other)
    session.flush()
    session.add(UserArea(user_id=other.id, area_id=1))
    session.commit()
    return Actor(other.id, "x", "owner")


# --- from listing to leaving


def test_owner_lists_and_staff_check(client: TestClient, empty: Session, sms: MemorySms) -> None:
    good = {"name": "Green PG", "address": "Lane 2, Neemrana", "guests": "MEN", "area_id": 1}
    login(client, "owner")
    for wrong in ({"name": ""}, {"address": " "}, {"guests": "x"}, {"area_id": 99}):
        assert post(client, "/properties/new", **{**good, **wrong}) == 400
    assert post(client, "/properties/new", **good) == 303
    assert post(client, "/properties/new", **{**good, "name": "GREEN pg"}) == 409
    mine = place(empty, "Green")
    page = f"/properties/{mine.id}"
    assert post(client, page, action="send") == 409  # no rooms yet
    data = {"action": "room", "room_name": "R1", "beds": "2", "rent": "2,500", "deposit": ""}
    for wrong in ({"beds": "51"}, {"beds": "x"}, {"rent": "0"}, {"deposit": "x"},
                  {"room_name": ""}):  # fmt: skip
        assert post(client, page, **{**data, **wrong}) == 400
    assert post(client, page, **data) == 303
    assert post(client, page, **data) == 409  # the same room again
    login(client, "worker")
    assert "Green PG" not in client.get("/rooms").text
    assert client.get(f"/rooms/{mine.id}").status_code == 404
    login(client, "owner")
    assert post(client, page, action="send") == 303
    assert post(client, page, action="verify", version=2) == 403
    login(client, "area_manager")
    assert "Green PG" in client.get("/properties?check=true").text
    assert post(client, page, action="verify", version=1) == 409  # not what is there now
    empty.expire_all()
    sms.sent.clear()
    assert post(client, page, action="verify", version=mine.version) == 303
    [(phone, message)] = sms.sent
    assert phone == PHONES["owner"] and "Green" not in message
    login(client, "worker")
    assert "Green PG" in client.get("/rooms").text
    assert "Green PG" not in client.get("/rooms?rent=2000").text
    assert "Green PG" not in client.get("/rooms?guests=WOMEN").text
    assert client.get(f"/rooms/{mine.id}").status_code == 200
    login(client, "area_manager")
    assert post(client, page, action="refuse", reason=" ") == 400
    assert post(client, page, action="refuse", reason="No fire exit") == 303
    login(client, "worker")
    assert client.get(f"/rooms/{mine.id}").status_code == 404


def test_from_request_to_leaving(client: TestClient, empty: Session, sms: MemorySms) -> None:
    home = place(empty)
    login(client, "worker")
    sms.sent.clear()
    ask = {"room_id": room(empty).id, "start_date": TODAY}
    assert post(client, f"/rooms/{home.id}", **{**ask, "start_date": TODAY - DAY}) == 400
    assert post(client, f"/rooms/{home.id}", **{**ask, "start_date": TODAY + 31 * DAY}) == 400
    assert post(client, f"/rooms/{home.id}", **ask) == 303
    assert post(client, f"/rooms/{home.id}", **ask) == 303  # a repeated tap
    other = {**ask, "room_id": room(empty, "Room 2").id}
    assert post(client, f"/rooms/{home.id}", **other) == 409
    [stay] = empty.scalars(select(Stay)).all()
    assert [phone for phone, _ in sms.sent] == [PHONES["owner"]]
    page = f"/stays/{stay.id}"
    assert post(client, page, action="confirm") == 403
    login(client, "owner")
    assert post(client, page, action="arrive") == 409
    sms.sent.clear()
    assert post(client, page, action="confirm") == 303
    assert post(client, page, action="confirm") == 409
    assert [phone for phone, _ in sms.sent] == [PHONES["worker"]]
    assert post(client, page, action="arrive") == 303
    login(client, "worker")
    assert post(client, page, action="cancel") == 409  # already there
    assert post(client, page, action="leaving", day=TODAY + 61 * DAY) == 400
    assert post(client, page, action="leaving", day="soon") == 400
    assert post(client, page, action="leaving", day=TODAY + 5 * DAY) == 303
    assert post(client, page, action="end", day=TODAY + DAY) == 400
    assert post(client, page, action="end", day=TODAY) == 303
    empty.expire_all()
    assert (stay.status, stay.end_date) == ("ENDED", TODAY)
    assert post(client, f"/rooms/{home.id}", **ask) == 303  # free to look again
    entries = empty.scalar(select(func.count()).where(AuditLog.entity == "stay"))
    assert entries and entries >= 5


def test_owner_sees_the_worker_only_after_confirming(client: TestClient, empty: Session) -> None:
    stay = asked(empty)
    person = empty.get_one(Worker, stay.worker_id)
    phone, page, api = PHONES["worker"], f"/stays/{stay.id}", f"/api/v1/stays/{stay.id}"
    secrets = (person.full_name, person.code, phone)

    def shown(url: str) -> list[bool]:
        content = client.get(url).text
        return [secret in content for secret in secrets]

    login(client, "owner")
    for url in (page, "/stays", api, "/api/v1/stays"):
        assert not any(shown(url)), url
    login(client, "worker")
    assert PHONES["owner"] not in client.get(page).text
    assert PHONES["owner"] not in client.get(f"/rooms/{stay.property_id}").text
    login(client, "owner")
    assert post(client, page, action="confirm") == 303
    assert shown(page) == [True, True, True]
    login(client, "worker")
    assert PHONES["owner"] in client.get(page).text
    login(client, "owner")
    post(client, page, action="arrive")
    post(client, page, action="end", day=TODAY)
    assert shown(page) == [True, True, False]  # the number goes, the record stays
    assert client.get(api).json()["worker_phone"] is None


def test_refused_and_cancelled_stay_anonymous(client: TestClient, empty: Session) -> None:
    owner, first = actor(empty, "owner"), asked(empty)
    name = empty.get_one(Worker, first.worker_id).full_name
    refused("reason_missing", service.refuse, empty, owner, first.id, " ")
    empty.rollback()
    service.refuse(empty, owner, first.id, "Room is being painted")
    second = asked(empty)
    service.confirm(empty, owner, second.id, None, utcnow())
    refused("reason_missing", service.cancel, empty, owner, second.id, "")
    empty.rollback()
    service.cancel(empty, as_worker(empty), second.id, "")
    login(client, "owner")
    for stay in (first, second):
        assert name not in client.get(f"/stays/{stay.id}").text
    assert len(service.free_beds(empty, service.get(empty, owner, second.id), utcnow())) == 4


# --- no double booking


def test_two_requests_for_the_last_bed(empty: Session) -> None:
    listing.save_room(
        empty, actor(empty, "area_manager"), place(empty).id, room(empty).id,
        listing.RoomInput("Room 1", 1, D(2200), D(1000)), utcnow(),
    )  # fmt: skip
    ids = [asked(empty, n).id for n in range(2)]
    owner, gate, results = actor(empty, "owner"), threading.Barrier(2), []

    def go(stay_id: int) -> None:
        with Session(get_engine()) as session:
            gate.wait()
            try:
                service.confirm(session, owner, stay_id, None, utcnow())
                results.append("ok")
            except AppError as exc:
                results.append(exc.code)

    threads = [threading.Thread(target=go, args=(i,)) for i in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["ok", "room_full"]
    refused("room_full", asked, empty, 2)


def test_database_refuses_a_double_booking(empty: Session) -> None:
    stay = moved_in(empty)
    row = {c.name: getattr(stay, c.name) for c in Stay.__table__.columns if c.name != "id"}
    other_bed = empty.scalars(select(Bed.id).where(Bed.id != stay.bed_id)).first()
    someone = stay.worker_id + 1
    for change in (
        {"worker_id": someone},  # same bed
        {"worker_id": someone, "status": "CONFIRMED", "start_date": TODAY + 20 * DAY},
        {"bed_id": other_bed},  # same person
        {"worker_id": someone, "bed_id": None},
        {"worker_id": someone, "bed_id": other_bed, "end_date": TODAY - DAY},
    ):
        with pytest.raises(DBAPIError):
            empty.execute(insert(Stay).values({**row, **change}))
        empty.rollback()


def test_next_person_moves_in_on_the_day_of_leaving(empty: Session) -> None:
    only = listing.RoomInput("Room 1", 1, D(2200), D(1000))
    manager, owner = actor(empty, "area_manager"), actor(empty, "owner")
    listing.save_room(empty, manager, place(empty).id, room(empty).id, only, utcnow())
    first = moved_in(empty)
    refused("room_full", asked, empty, 1, "Room 1", 10)
    empty.rollback()
    me, leaving = as_worker(empty), TODAY + 10 * DAY
    service.plan_leaving(empty, me, first.id, leaving, utcnow())
    refused("room_full", asked, empty, 1, "Room 1", 9)
    empty.rollback()
    second = asked(empty, 1, "Room 1", 10)
    service.confirm(empty, owner, second.id, None, utcnow())
    # The bed is promised, so the first can neither stay on nor leave later.
    refused("bed_taken", service.plan_leaving, empty, me, first.id, None, utcnow())
    later = utcnow() + timedelta(days=10)
    refused("too_early", service.arrive, empty, owner, second.id, utcnow())
    empty.rollback()
    refused("bed_not_empty", service.arrive, empty, owner, second.id, later)
    service.end(empty, me, first.id, leaving, later)
    service.arrive(empty, owner, second.id, later)
    assert second.bed_id == first.bed_id


def test_one_room_at_a_time(empty: Session) -> None:
    moved_in(empty)
    refused("has_room", asked, empty, 0, "Room 2")
    empty.rollback()
    manager = actor(empty, "area_manager")
    code = empty.get_one(Worker, as_worker(empty).worker_id).code
    args = (place(empty).id, room(empty, "Room 2").id, code, TODAY, utcnow())
    refused("has_room", service.allot, empty, manager, *args)


def test_late_answer_starts_today(empty: Session) -> None:
    stay = asked(empty)
    service.confirm(empty, actor(empty, "owner"), stay.id, None, utcnow() + timedelta(days=3))
    assert stay.start_date == TODAY + 3 * DAY


# --- rooms, beds and the check


def test_owner_changes_need_a_new_check(empty: Session) -> None:
    owner, manager = actor(empty, "owner"), actor(empty, "area_manager")
    home, first = place(empty), room(empty)
    stay = moved_in(empty)
    now = utcnow()

    def save(beds: int, rent: int, who: Actor = owner) -> None:
        data = listing.RoomInput("Room 1", beds, D(rent), D(1000))
        listing.save_room(empty, who, home.id, first.id, data, now)

    save(4, 2600)  # a new rent is no reason to check, and does not touch the agreed one
    assert first.checked and home.status == "VERIFIED" and stay.rent == 2200
    save(6, 2600)
    assert not first.checked and home.status == "VERIFIED"
    assert listing.count_to_check(empty, manager) == 2  # with the sample one
    _, offered = service.offer(empty, as_worker(empty, 3), home.id, now)
    assert "Room 1" not in {r.name for r, _, _ in offered}
    refused("place_not_found", asked, empty, 3)
    empty.rollback()
    listing.verify(empty, manager, home.id, home.version, now)
    assert first.checked
    refused("beds_in_use", save, 0, 2600)
    empty.rollback()
    save(1, 2600)
    open_beds = empty.scalars(select(Bed.id).where(Bed.room_id == first.id, ~Bed.closed)).all()
    assert open_beds == [stay.bed_id]  # the free ones were closed
    waiting = asked(empty, 3, "Room 2")
    values = {"name": home.name, "address": "Another street", "guests": "ANY", "notes": ""}
    listing.change(empty, owner, home.id, values)
    assert home.status == "WAITING" and stay.status == "STAYING"
    refused("place_not_checked", service.confirm, empty, owner, waiting.id, None, now)
    empty.rollback()
    listing.verify(empty, manager, home.id, home.version, now)
    listing.change(empty, manager, home.id, {**values, "notes": "Quiet"})
    assert home.status == "VERIFIED"  # our own staff have seen it


def test_photos(client: TestClient, empty: Session, files: Path) -> None:
    home = place(empty)
    page = f"/properties/{home.id}"
    login(client, "owner")

    def send(content: bytes) -> Any:
        data = {"csrf_token": csrf(client), "action": "photo"}
        sent = {"photo": ("p.jpg", content, "image/jpeg")}
        return client.post(page, data=data, files=sent, follow_redirects=False).status_code

    assert send(b"<html>") == 400
    assert [send(jpeg()) for _ in range(4)] == [303, 303, 303, 409]
    empty.expire_all()
    assert home.status == "WAITING"
    photos = empty.scalars(select(PropertyPhoto)).all()
    assert len(list(files.rglob("*.jpg"))) == 3
    urls = listing.photo_urls(empty, actor(empty, "owner"), home, utcnow())
    link = urls[photos[0].id]
    assert client.get(link).status_code == 200
    login(client, "worker")
    assert client.get(link).status_code == 400  # someone else's link
    login(client, "owner")
    assert post(client, page, action="remove_photo", photo_id=photos[0].id) == 303
    assert len(list(files.rglob("*.jpg"))) == 2


def test_staff_enter_and_allot(client: TestClient, empty: Session, sms: MemorySms) -> None:
    owner, me = user(empty, "owner"), as_worker(empty).worker_id
    code = empty.get_one(Worker, me).code
    login(client, "area_manager")
    form = {"name": "By Staff", "address": "Lane 9", "guests": "ANY", "area_id": 1}
    assert post(client, "/properties/new", **form) == 400
    assert post(client, "/properties/new", **form, owner_id=user(empty, "hr").id) == 400
    assert post(client, "/properties/new", **form, owner_id=owner.id) == 303
    home = place(empty)
    give = {"action": "allot", "room_id": room(empty).id, "start_date": TODAY}
    page = f"/properties/{home.id}"
    assert post(client, page, **give, worker_code="NOBODY") == 400
    other_room = {**give, "room_id": room(empty, "Hall").id}
    assert post(client, page, **other_room, worker_code=code) == 404  # not in this property
    sms.sent.clear()
    assert post(client, page, **give, worker_code=code) == 303
    assert {phone for phone, _ in sms.sent} == {PHONES["owner"], PHONES["worker"]}
    [stay] = empty.scalars(select(Stay)).all()
    assert stay.status == "CONFIRMED" and stay.worker_id == me
    empty.execute(update(Worker).where(Worker.id == me + 1).values(status="PENDING"))
    empty.commit()
    refused("not_verified_yet", asked, empty, 1)
    login(client, "owner")
    assert post(client, page, **give, worker_code=code) == 403


# --- who may see what


def test_each_sees_only_their_own(client: TestClient, empty: Session) -> None:
    home, stay = place(empty), asked(empty)
    paths = [f"/properties/{home.id}", f"/properties/{home.id}/edit", f"/stays/{stay.id}"]
    actions: list[tuple[str, dict[str, Any]]] = [
        (paths[0], {"action": "send"}),
        (paths[0], {"action": "room", "room_name": "X", "beds": 1, "rent": 10}),
        (paths[0], {"action": "remove_photo", "photo_id": 1}),
        (paths[1], {"name": "Mine now", "address": "Lane 9", "guests": "ANY"}),
        (paths[2], {"action": "confirm"}),
        (paths[2], {"action": "refuse", "reason": "x"}),
        (paths[2], {"action": "end", "day": TODAY}),
    ]
    stranger(empty)
    empty.add(Area(code="OTHER", name="Other", state="Haryana"))
    empty.flush()
    area = empty.scalars(select(Area.id).where(Area.code == "OTHER")).one()
    manager = User(phone="+919822222222", full_name="Far Manager", role="area_manager")
    empty.add(manager)
    empty.flush()
    empty.add(UserArea(user_id=manager.id, area_id=area))
    empty.commit()
    for phone in ("+919811111111", manager.phone):
        login(client, "", phone=phone)
        for path in paths:
            assert client.get(path).status_code == 404, path
        for path, data in actions:
            assert post(client, path, **data) == 404, (path, data)
        assert client.get(f"/api/v1/stays/{stay.id}").status_code == 404
        assert client.get("/api/v1/stays").json() == []
        assert home.name not in client.get("/properties").text
    for role in ("hr", "payroll"):
        login(client, role)
        for path in [*paths, "/properties", "/properties/new", "/stays", "/rooms"]:
            assert client.get(path).status_code == 403, (role, path)
        assert post(client, paths[2], action="confirm") in (403, 404)
    login(client, "worker")
    for path in ("/properties", paths[0], paths[1]):
        assert client.get(path).status_code == 403
    # A different worker, and one of another area.
    empty.execute(
        update(User).where(User.phone == PHONES["worker"]).values(worker_id=stay.worker_id + 1)
    )
    empty.commit()
    login(client, "worker")
    assert client.get(paths[2]).status_code == 404
    assert post(client, paths[2], action="cancel") == 404
    empty.execute(update(Worker).where(Worker.id == stay.worker_id + 1).values(area_id=area))
    empty.commit()
    assert client.get(f"/rooms/{home.id}").status_code == 404
    assert home.name not in client.get("/rooms").text
    token = {"X-CSRF-Token": csrf(client)}
    body = {"room_id": room(empty).id, "start_date": str(TODAY)}
    assert client.post("/api/v1/stays", json=body, headers=token).status_code == 404


def test_blocked_owner_is_not_shown(empty: Session) -> None:
    empty.execute(update(User).where(User.phone == PHONES["owner"]).values(is_active=False))
    empty.commit()
    assert service.offers(empty, as_worker(empty), None, "", 1, utcnow()) == ([], False)
    refused("place_not_found", asked, empty)


def test_rent_never_reaches_wages(small: Session) -> None:
    from app.modules.payroll.models import DEDUCTION_KINDS

    assert not {"RENT", "DEPOSIT", "FEE"} & set(DEDUCTION_KINDS)
    names = {c.name for c in Payslip.__table__.columns}
    assert not {"rent", "deposit", "stay_id"} & names
    linked = {k.column.table.name for t in ("payslip", "wage_deduction", "invoice")
              for k in Payslip.metadata.tables[t].foreign_keys}  # fmt: skip
    assert not linked & {"stay", "room", "property", "bed"}


# --- tickets about a room


def test_owner_sees_a_shared_room_ticket(client: TestClient, empty: Session) -> None:
    stay = moved_in(empty)
    person = empty.get_one(Worker, stay.worker_id)
    empty.execute(text("TRUNCATE ticket CASCADE"))
    empty.commit()
    login(client, "worker")
    water = ticket_form(kind="STAY", category="WATER", details="No water since morning")
    unsafe = ticket_form(kind="STAY", category="SAFETY", details="Broken stairs")
    assert post(client, "/tickets/new", **water) == 303
    assert post(client, "/tickets/new", **unsafe) == 303
    first, second = empty.scalars(select(Ticket).order_by(Ticket.id)).all()
    assert first.stay_id == second.stay_id == stay.id
    login(client, "owner")
    assert client.get(f"/tickets/{first.id}").status_code == 404  # not before we share it
    login(client, "area_manager")
    assert "Room 1" in client.get(f"/tickets/{first.id}").text
    assert post(client, f"/tickets/{first.id}", action="share") == 303
    login(client, "admin")
    assert post(client, f"/tickets/{second.id}", action="share") == 409  # private, never
    login(client, "owner")
    page = client.get(f"/tickets/{first.id}").text
    assert "No water" in page and "Room 1" in page
    assert person.full_name not in page and PHONES["worker"] not in page
    assert client.get(f"/tickets/{second.id}").status_code == 404
    assert post(client, f"/tickets/{first.id}", action="comment", text="Pump repaired") == 303
    assert post(client, f"/tickets/{first.id}", action="take") == 403
    login(client, "worker")
    assert "Pump repaired" not in client.get(f"/tickets/{first.id}").text
    other = stranger(empty)
    login(client, "", phone="+919811111111")
    assert other and client.get(f"/tickets/{first.id}").status_code == 404
    login(client, "hr")
    assert client.get(f"/tickets/{first.id}").status_code == 404


# --- import and pages


def test_import_of_rooms(admin: TestClient, empty: Session) -> None:  # noqa: F811
    login(admin, "admin")
    phone = PHONES["owner"].removeprefix("+91")
    head = ["Owner Phone", "PG Name", "Address", "For", "Room", "Beds", "Rent", "Deposit", "Area"]
    content = as_csv(
        [
            [phone, "Import PG", "Lane 1", "Men", "1", "3", "2000", "", "NEEMRANA"],
            [phone, "Import PG", "Lane 1", "Men", "2", "4", "2100", "500", "NEEMRANA"],
            [phone, "import pg", "Lane 1", "Men", "2", "4", "2100", "500", "NEEMRANA"],
            ["9812345678", "Import PG", "Lane 1", "Men", "1", "3", "2000", "", "NEEMRANA"],
            [phone, "Import PG", "Lane 1", "Men", "3", "0x", "2000", "", "NEEMRANA"],
            [phone, "Shanti PG (sample)", "Lane 1", "Any", "Room 1", "3", "2000", "", "NEEMRANA"],
        ],
        head,
    )
    batch = upload(admin, "room", content)
    found = rows(empty, batch.id)
    assert [found[n][0] for n in sorted(found)] == ["VALID", "VALID"] + ["ERROR"] * 4
    assert post(admin, f"/admin/imports/{batch.id}") == 303
    made = place(empty, "Import PG")
    assert (made.status, made.guests) == ("WAITING", "MEN")
    here = {r.name: beds for r, beds, _ in listing.rooms(empty, made, utcnow())}
    assert here == {"1": 3, "2": 4}
    assert admin.get("/admin/imports/template/room.csv").status_code == 200


def test_pages_in_both_languages(client: TestClient, small: Session) -> None:
    """The sample data: the demo worker has a bed, one request and one arrival are waiting."""
    home, new = place(small), place(small, "New Block")
    stays = {s.status: s.id for s in small.scalars(select(Stay).order_by(Stay.id.desc()))}
    pages = {
        "worker": ["/", "/stays", f"/stays/{stays['STAYING']}", "/rooms", f"/rooms/{home.id}"],
        "owner": ["/", "/stays", "/stays?group=staying", "/properties", "/properties/new",
                  f"/properties/{home.id}", f"/properties/{home.id}/edit", "/tickets",
                  *(f"/stays/{i}" for i in stays.values())],
        "area_manager": ["/", "/stays?group=coming", "/properties?check=true", "/properties",
                         f"/properties/{new.id}", "/properties/new",
                         *(f"/stays/{i}" for i in stays.values())],
        "admin": ["/", "/stays", "/properties", f"/properties/{home.id}", "/admin/imports"],
    }  # fmt: skip
    # The demo worker's own stay is the oldest one.
    pages["worker"][2] = f"/stays/{small.scalars(select(func.min(Stay.id))).one()}"
    for role, paths in pages.items():
        login(client, role)
        for lang in ("en", "hi"):
            client.get(f"/lang/{lang}")
            for path in paths:
                response = client.get(path)
                assert response.status_code == 200, (role, path)
                assert len(response.content) < 200_000
