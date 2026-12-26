import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.files import clean_jpeg
from app.modules.auth.models import Area, Consent, User, UserArea
from app.modules.workers import rules
from app.modules.workers.models import Document, Worker
from tests.helpers import code_sent, csrf, details, jpeg, login, segment

NEW = "+919444444444"


def send(client: TestClient, url: str, photo: bytes | None = None, **data: Any) -> tuple[int, str]:
    """Post a multipart form; the status and where it redirects to."""
    files = {"photo": ("p.jpg", photo, "image/jpeg")} if photo else {"photo": ("", b"")}
    form = {"csrf_token": csrf(client), **data}
    response = client.post(url, data=form, files=files, follow_redirects=False)
    return response.status_code, response.headers.get("location", "")


def new_worker(session: Session) -> Worker:
    return session.scalars(select(Worker).where(Worker.code.startswith("SS-"))).one()


def enrol_self(client: TestClient) -> None:
    login(client, "", phone=NEW)
    assert send(client, "/enrol", jpeg(), **details()) == (303, "/")


def test_age_rule() -> None:
    assert rules.eighteenth_birthday(date(2008, 2, 29)) == date(2026, 3, 1)
    values = {"full_name": "Ab", "skill": "Helper", "home_state": "u.p."}
    for born, problems in [
        ("26/12/2008", ["under_18"]),
        ("25/12/2008", []),
        ("2008-12-25", []),
        ("31/02/1990", ["dob_invalid"]),
        ("", ["dob_invalid"]),
        ("01/01/1900", ["dob_invalid"]),
    ]:
        assert rules.check(values | {"date_of_birth": born}, date(2026, 12, 25))[1] == problems


def test_database_refuses_minors_and_full_aadhaar(small: Session) -> None:
    def add(changes: dict[str, Any]) -> None:
        base: dict[str, Any] = {
            "area_id": 1,
            "code": "X",
            "full_name": "X Y",
            "skill": "helper",
            "home_state": "Bihar",
            "date_of_birth": date(1990, 1, 1),
            "enrolled_on": date(2026, 12, 25),
        }
        small.add(Worker(**{**base, **changes}))
        small.flush()

    cases: list[tuple[dict[str, Any], str]] = [
        ({"date_of_birth": date(2008, 12, 26)}, "adult"),
        ({"date_of_birth": None}, "has_birth_date"),
        ({"aadhaar_last4": "12a4"}, "aadhaar_last4"),
    ]
    for changes, rule in cases:
        with pytest.raises(IntegrityError, match=rule):
            add(changes)
        small.rollback()


def test_worker_enrols_and_is_verified(client: TestClient, small: Session, files: Path) -> None:
    login(client, "", phone=NEW)
    assert client.get("/").url.path == "/enrol"
    assert send(client, "/enrol", None, **details())[0] == 400  # photo needed
    assert send(client, "/enrol", jpeg(), **details(year="2015"))[0] == 400
    assert send(client, "/enrol", jpeg(), **details(area_id="99"))[0] == 400
    assert send(client, "/enrol", jpeg(), **details()) == (303, "/")
    assert send(client, "/enrol", jpeg(), **details())[0] == 409  # double tap
    worker = new_worker(small)
    assert worker.status == "PENDING" and len(list(files.rglob("*.jpg"))) == 1
    assert "जाँच बाकी" in client.get("/").text

    login(client, "area_manager")
    assert "Ramesh Kumar" in client.get("/workers?status=PENDING").text
    url = f"/workers/{worker.id}"
    assert send(client, url, action="approve", identity_kind="")[0] == 400
    full = "123412341234"
    assert (
        send(client, url, action="approve", identity_kind="AADHAAR", aadhaar_last4=full)[0] == 400
    )
    assert send(client, url, action="reject", reason=" ")[0] == 400
    assert send(client, url, action="reject", reason="Wrong birth date")[0] == 303

    login(client, "", phone=NEW)
    assert "Wrong birth date" in client.get("/").text
    assert client.get(f"{url}/edit").status_code == 200
    assert send(client, f"{url}/edit", jpeg(20), **details(day="6"))[0] == 303
    small.refresh(worker)
    assert worker.status == "PENDING" and worker.date_of_birth == date(1995, 7, 6)
    assert len(list(files.rglob("*.jpg"))) == 1  # the old photo is gone

    login(client, "area_manager")
    form: dict[str, Any] = {
        "action": "approve",
        "identity_kind": "AADHAAR",
        "aadhaar_last4": "1234",
    }
    assert send(client, url, **form)[0] == 303
    assert send(client, url, **form)[0] == 409
    small.refresh(worker)
    assert worker.status == "VERIFIED" and worker.aadhaar_last4 == "1234"

    login(client, "", phone=NEW)
    assert send(client, f"{url}/edit", **details())[0] == 409


def start_assisted(client: TestClient, url: str = "/workers/enrol", phone: str = NEW) -> str:
    assert send(client, url, phone=phone) == (303, "/workers/enrol/code")
    return code_sent()


def test_manager_enrols_with_the_workers_code(client: TestClient, small: Session) -> None:
    login(client, "area_manager")
    code = start_assisted(client)
    assert "हम आपका नाम" in client.get("/workers/enrol/code").text  # Hindi on an English page
    assert send(client, "/workers/enrol/code", code=code)[0] == 400  # consent not ticked
    status, form = send(client, "/workers/enrol/code", code=code, agreed="true")
    assert status == 303 and re.fullmatch(r"/workers/enrol/\d+", form)
    status, page = send(client, form, jpeg(), **details())
    assert status == 303 and client.get(page).status_code == 200
    manager = small.scalars(select(User).where(User.role == "area_manager")).one()
    user = small.scalars(select(User).where(User.phone == NEW)).one()
    consent = small.scalars(select(Consent).where(Consent.user_id == user.id)).one()
    assert user.worker_id == new_worker(small).id and user.enrolled_by == manager.id
    assert consent.assisted_by == manager.id


def test_enrol_code_is_not_a_login_code(client: TestClient) -> None:
    login(client, "area_manager")
    code = start_assisted(client)
    token = client.cookies["enrol"]
    client.cookies.clear()
    client.cookies.set("login", token)
    assert client.post("/api/v1/auth/verify", json={"code": code}).status_code == 400


def test_staff_numbers_cannot_be_enrolled(client: TestClient) -> None:
    login(client, "area_manager")
    code = start_assisted(client, phone="+919000000003")
    assert send(client, "/workers/enrol/code", code=code, agreed="true")[0] == 409


def test_enrolment_stays_inside_the_managers_area(client: TestClient, small: Session) -> None:
    other = Area(code="BAWAL", name="Bawal", state="Haryana")
    rival = User(phone="+919555555555", full_name="Other Manager", role="area_manager")
    small.add_all([other, rival])
    small.flush()
    small.add(UserArea(user_id=rival.id, area_id=other.id))
    small.commit()
    login(client, "area_manager")
    code = start_assisted(client)
    _, form = send(client, "/workers/enrol/code", code=code, agreed="true")
    assert send(client, form, jpeg(), **details(area_id=str(other.id)))[0] == 400

    login(client, "", phone=rival.phone)
    assert client.get(form).status_code == 404  # someone else's enrolment
    assert send(client, form, jpeg(), **details(area_id=str(other.id)))[0] == 404
    login(client, "area_manager")
    assert send(client, form, jpeg(), **details())[0] == 303

    worker = new_worker(small)
    login(client, "", phone=rival.phone)
    url = f"/workers/{worker.id}"
    assert "Ramesh Kumar" not in client.get("/workers").text
    assert client.get("/api/v1/workers").json() == []
    for path in (url, f"{url}/edit", f"{url}/phone", f"/api/v1{url}"):
        assert client.get(path).status_code == 404, path
    assert send(client, url, action="approve", identity_kind="PAN")[0] == 404
    assert send(client, f"{url}/edit", **details())[0] == 404
    small.refresh(worker)
    assert worker.status == "PENDING"


@pytest.mark.parametrize("role", ["worker", "hr", "owner", "payroll"])
def test_other_roles_cannot_open_worker_records(
    client: TestClient, small: Session, role: str
) -> None:
    waiting = small.scalars(select(Worker).where(Worker.code == "SAMPLE-P01")).one()
    login(client, role)
    url = f"/workers/{waiting.id}"
    for path in ("/workers", url, f"{url}/edit", "/workers/enrol", "/api/v1/workers"):
        assert client.get(path).status_code == 403, path
    assert send(client, url, action="approve", identity_kind="PAN")[0] == 403
    assert send(client, f"{url}/edit", **details())[0] in (403, 404)
    assert send(client, "/workers/enrol", phone=NEW)[0] == 403


def test_photo_links_are_personal_and_signed(client: TestClient, small: Session) -> None:
    enrol_self(client)
    link = re.search(r'src="(/files/[^"]+)"', client.get("/me").text)
    assert link
    url = link[1].replace("&amp;", "&")
    shown = client.get(url)
    assert shown.status_code == 200 and shown.headers["content-type"] == "image/jpeg"
    assert client.get(url[:-1] + ("0" if url[-1] != "0" else "1")).status_code == 400
    assert client.get(url.split("?")[0]).status_code == 400
    assert client.get(re.sub(r"expires=\d+", "expires=9999999999", url)).status_code == 400
    login(client, "hr")
    assert client.get(url).status_code == 400
    client.cookies.clear()
    assert client.get(url).url.path == "/login"


def test_photo_loses_its_location() -> None:
    photo = jpeg(extra=segment(0xE0, b"JFIF") + segment(0xE1, b"Exif GPS 27.98") + b"")
    cleaned = clean_jpeg(photo)
    assert b"GPS" not in cleaned and b"JFIF" in cleaned and cleaned.endswith(b"DATA\xff\xd9")


@pytest.mark.parametrize(
    "content",
    [
        b"<html>",
        b"\xff\xd8\xff",
        jpeg()[:-2],
        jpeg(side=9000),
        jpeg(side=0),
        b"\xff\xd8" + segment(0xDA, b"\x01") + b"\xff\xd9",
        b"\xff\xd8\xff" + b"\0" * (5 * 1024 * 1024),
    ],
)
def test_bad_photos_are_refused(content: bytes) -> None:
    with pytest.raises(AppError, match="photo_"):
        clean_jpeg(content)


def test_very_large_requests_are_refused_unread(client: TestClient) -> None:
    login(client, "", phone=NEW)
    assert client.post("/enrol", content=b"x" * (14 * 1024 * 1024)).status_code == 413
    assert client.post("/enrol", content=iter([b"x"])).status_code == 413


def test_adding_a_number_to_an_existing_worker(client: TestClient, small: Session) -> None:
    worker = small.scalars(select(Worker).where(Worker.code == "SAMPLE-P01")).one()
    login(client, "area_manager")
    code = start_assisted(client, f"/workers/{worker.id}/phone")
    status, page = send(client, "/workers/enrol/code", code=code, agreed="true")
    assert (status, page) == (303, f"/workers/{worker.id}")
    user = small.scalars(select(User).where(User.phone == NEW)).one()
    assert user.worker_id == worker.id
    assert "9444444444" in client.get(page).text


def test_possible_duplicate_is_shown(client: TestClient, small: Session) -> None:
    worker = small.scalars(select(Worker).where(Worker.code == "SAMPLE-P01")).one()
    login(client, "area_manager")
    assert "SAMPLE-P04" in client.get(f"/workers/{worker.id}").text
    assert small.scalar(select(Document.id).where(Document.worker_id == worker.id)) is None
