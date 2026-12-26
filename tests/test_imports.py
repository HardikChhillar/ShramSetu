import csv
import io
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import jobs
from app.core.audit import AuditLog
from app.core.permissions import Actor
from app.modules.auth.models import User, UserArea
from app.modules.imports import service
from app.modules.imports.models import ImportBatch, ImportRow
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from tests.helpers import csrf, login, post

HEAD = ["Worker Name", "D.O.B", "Skill", "Home State", "Area", "Mobile No.", "Emp Code"]
AADHAAR = "234523452345"


def person(n: int, **changes: str) -> list[str]:
    base = {
        "name": f"Worker {'ABCDEFGHIJKLMNOPQRSTUVWXYZ'[n % 26]}{'abcdefghij'[n // 26 % 10]}",
        "dob": "15/08/1990",
        "skill": "Helper",
        "state": "Bihar",
        "area": "Neemrana",
        "phone": f"98{n:08}",
        "code": f"E{n}",
    }
    return list((base | changes).values())


def as_csv(rows: list[list[str]], head: list[str] | None = None) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows([head or HEAD, *rows])
    return out.getvalue().encode()


def upload(client: TestClient, kind: str, content: bytes, name: str = "list.csv") -> ImportBatch:
    form = {"csrf_token": csrf(client), "kind": kind}
    response = client.post("/admin/imports", data=form, files={"file": (name, content)})
    assert response.status_code == 200, response.text
    return ImportBatch(id=int(response.url.path.rsplit("/", 1)[1]))


def rows(session: Session, batch_id: int) -> dict[int, tuple[str, list[str]]]:
    session.expire_all()
    found = session.scalars(select(ImportRow).where(ImportRow.batch_id == batch_id))
    return {row.number: (row.status, row.problems) for row in found}


def status(session: Session, batch_id: int) -> str:
    session.expire_all()
    return session.get_one(ImportBatch, batch_id).status


def imported(session: Session) -> int:
    return session.scalar(select(func.count(Worker.id)).where(~Worker.is_sample)) or 0


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    login(client, "admin")
    return client


def test_workers_are_checked_then_imported(admin: TestClient, small: Session, files: Path) -> None:
    good = [person(n) for n in range(3)] + [person(3, phone="", code="")]
    bad = [
        person(10, name="R2 D2", dob="1/1/2015", skill="wizard", state="Mars", area="Atlantis"),
        person(11, phone="9000000001"),
        person(12, phone="9800000000"),
        person(13, code="E1"),
        person(14, phone="12345"),
        person(15, name="Worker Aa"),  # same name and birth date as row 2
    ]
    batch = upload(admin, "worker", as_csv(good + bad))
    found = rows(small, batch.id)
    assert [found[n][0] for n in range(2, 6)] == ["VALID"] * 4
    assert found[6][1] == sorted(
        ["name_invalid", "under_18", "skill_invalid", "state_invalid", "area_unknown"]
    )
    assert [found[n][1] for n in range(7, 12)] == [
        ["phone_registered"],
        ["phone_repeated"],
        ["code_used"],
        ["phone_invalid"],
        ["same_person"],
    ]
    assert found[11][0] == "WARNING"
    assert imported(small) == 0  # a dry run adds nothing
    assert list(files.rglob("*.*")) == []  # and the uploaded file is gone

    assert post(admin, f"/admin/imports/{batch.id}", already_checked="true") == 303
    assert status(small, batch.id) == "DONE" and imported(small) == 4
    first = small.scalars(select(Worker).where(Worker.code == "E0")).one()
    assert first.status == "VERIFIED" and first.date_of_birth == date(1990, 8, 15)
    user = small.scalars(select(User).where(User.worker_id == first.id)).one()
    assert user.phone == "+919800000000" and user.role == "worker"
    assert small.scalars(select(Worker).where(Worker.code.startswith("SS-"))).one()
    done = small.scalars(select(ImportRow).where(ImportRow.status == "IMPORTED")).all()
    assert all(row.data == {} and row.target_id for row in done)
    entry = small.scalars(
        select(AuditLog).where(AuditLog.entity == "worker", AuditLog.entity_id == str(first.id))
    ).one()
    assert entry.actor_user_id == small.scalars(select(User.id).where(User.role == "admin")).one()
    assert post(admin, f"/admin/imports/{batch.id}") == 409  # cannot run twice

    login(admin, "", phone="9800000000", consent=False)
    assert admin.get("/").url.path == "/consent"


def test_warnings_are_imported_only_when_asked(admin: TestClient, small: Session) -> None:
    twins = [person(1), person(2, name="Worker Ba")]
    batch = upload(admin, "worker", as_csv(twins))
    assert post(admin, f"/admin/imports/{batch.id}", include_warnings="true") == 303
    assert imported(small) == 2
    assert small.scalars(select(Worker.status).where(~Worker.is_sample).distinct()).all() == [
        "PENDING"
    ]


def test_full_aadhaar_numbers_are_never_kept(admin: TestClient, small: Session) -> None:
    content = as_csv(
        [
            [*person(1), AADHAAR, "0042"],
            [*person(2, code=AADHAAR), "", ""],
            [*person(3, phone="2345 2345 2345"), "", ""],
            [*person(4), "", AADHAAR],
        ],
        [*HEAD, "Aadhaar No", "Aadhaar last 4"],
    )
    batch = upload(admin, "worker", content)
    found = rows(small, batch.id)
    assert found[2][0] == "VALID"
    assert "aadhaar_found" in found[3][1] and "aadhaar_found" in found[4][1]
    assert found[5][1] == ["last4_invalid"]
    stored = str([row.data for row in small.scalars(select(ImportRow))])
    assert AADHAAR not in stored and "2345 2345" not in stored
    page = admin.get(f"/admin/imports/{batch.id}/report.csv").text
    assert AADHAAR not in page and "2345 2345" not in page


def test_excel_values(admin: TestClient, small: Session) -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(HEAD)
    sheet.append(
        ["Sita Devi", datetime(1992, 3, 4), "Packer", "U.P.", "NEEMRANA", 9812345678, 1001]  # noqa: DTZ001
    )
    sheet.append([None] * 7)
    sheet.append(["Gita Devi", "04-03-1993", "Machine Operator", "Orissa", "neemrana", None, 7.0])
    out = io.BytesIO()
    book.save(out)
    batch = upload(admin, "worker", out.getvalue(), "list.xlsx")
    assert {status for status, _ in rows(small, batch.id).values()} == {"VALID"}
    assert post(admin, f"/admin/imports/{batch.id}") == 303
    sita = small.scalars(select(Worker).where(Worker.code == "1001")).one()
    assert (sita.date_of_birth, sita.skill, sita.home_state) == (
        date(1992, 3, 4),
        "packer",
        "Uttar Pradesh",
    )
    assert small.scalars(select(Worker.skill).where(Worker.code == "7")).one() == "machine_operator"


def test_industries_with_hr_and_owners(admin: TestClient, small: Session) -> None:
    head = ["Company Name", "Area", "HR Name", "HR Mobile"]
    content = as_csv(
        [
            ["Zenith Tools", "NEEMRANA", "Asha Rao", "9811111111"],
            ["zenith tools", "NEEMRANA", "", ""],
            ["Aravali Auto Parts", "NEEMRANA", "", ""],
            ["Quiet Works", "NEEMRANA", "Only Name", ""],
        ],
        head,
    )
    batch = upload(admin, "industry", content)
    found = rows(small, batch.id)
    assert found[2][0] == "VALID"
    assert [found[n][1] for n in (3, 4, 5)] == [
        ["industry_exists"],
        ["industry_exists"],
        ["hr_incomplete"],
    ]
    assert post(admin, f"/admin/imports/{batch.id}") == 303
    industry = small.scalars(select(Industry).where(Industry.name == "Zenith Tools")).one()
    hr = small.scalars(select(User).where(User.phone == "+919811111111")).one()
    assert (hr.role, hr.industry_id) == ("hr", industry.id)

    owners = as_csv([["Mohan Lal", "9822222222", "Neemrana"]], ["Owner Name", "Phone", "Location"])
    batch = upload(admin, "owner", owners)
    assert post(admin, f"/admin/imports/{batch.id}") == 303
    owner = small.scalars(select(User).where(User.phone == "+919822222222")).one()
    assert owner.role == "owner"
    assert small.scalars(select(UserArea.area_id).where(UserArea.user_id == owner.id)).one() == 1


def test_a_stopped_import_continues_without_repeats(
    admin: TestClient, small: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "CHUNK", 10)
    batch = upload(admin, "worker", as_csv([person(n) for n in range(25)]))
    create, calls = service._create, []

    def crash_on_second(*args: object) -> list[int]:
        ids = create(*args)  # type: ignore[arg-type]
        calls.append(len(ids))
        if len(calls) == 2:
            raise RuntimeError("power cut")
        return ids

    monkeypatch.setattr(service, "_create", crash_on_second)
    with pytest.raises(RuntimeError):
        service.confirm(small, admin_actor(small), batch.id, False, False)
        jobs.run_import.fn(batch.id)
    assert status(small, batch.id) == "IMPORTING" and imported(small) == 10
    assert post(admin, f"/admin/imports/{batch.id}/again") == 303
    assert status(small, batch.id) == "DONE" and imported(small) == 25
    jobs.run_import.fn(batch.id)
    assert imported(small) == 25


def admin_actor(session: Session) -> Actor:
    user = session.scalars(select(User).where(User.role == "admin")).one()
    return Actor(user_id=user.id, name=user.full_name, role="admin")


def test_number_taken_after_the_check(admin: TestClient, small: Session) -> None:
    batch = upload(admin, "worker", as_csv([person(1), person(2)]))
    small.add(User(phone="+919800000001", full_name="Got There First", role="owner"))
    small.commit()
    assert post(admin, f"/admin/imports/{batch.id}") == 303
    assert rows(small, batch.id)[2] == ("ERROR", ["phone_registered"])
    assert status(small, batch.id) == "DONE" and imported(small) == 1


def test_report_can_be_corrected_and_is_safe_to_open(admin: TestClient, small: Session) -> None:
    batch = upload(admin, "worker", as_csv([person(1, name='=HYPERLINK("x1")', skill="wizard")]))
    assert admin.get("/lang/en").status_code == 200
    text = admin.get(f"/admin/imports/{batch.id}/report.csv").content.decode("utf-8-sig")
    [line] = csv.DictReader(io.StringIO(text))
    assert line["full_name"].startswith("'=") and "Choose a skill" in line["problem"]
    assert line["phone"] == "9800000001"
    fixed = as_csv(
        [list((line | {"full_name": "Fixed Name", "skill": "helper"}).values())], list(line)
    )
    again = upload(admin, "worker", fixed)
    assert rows(small, again.id)[2] == ("VALID", [])


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("a.csv", b"Name,Skill\nA,helper\n", "columns_missing"),
        ("a.csv", as_csv([], [*HEAD, "Name"]), "columns_repeated"),
        ("a.csv", as_csv([]), "file_empty"),
        ("a.csv", "नाम\n".encode("utf-16-le").replace(b"\0", b"\xff"), "file_not_utf8"),
        ("a.xlsx", b"PK\x03\x04 broken", "file_unreadable"),
    ],
)
def test_unusable_files_say_why(
    admin: TestClient, small: Session, files: Path, name: str, content: bytes, code: str
) -> None:
    batch = upload(admin, "worker", content, name)
    assert small.get_one(ImportBatch, batch.id).error == code
    assert list(files.rglob("*.*")) == []


@pytest.mark.parametrize("name", ["a.exe", "a.xlsx", "a.csv"])
def test_wrong_file_types(admin: TestClient, name: str) -> None:
    content = b"PK\x03\x04" if name == "a.csv" else b"MZ"
    form = {"csrf_token": csrf(admin), "kind": "worker"}
    response = admin.post("/admin/imports", data=form, files={"file": (name, content)})
    assert response.status_code == 400


def test_deleting_an_upload(admin: TestClient, small: Session) -> None:
    batch = upload(admin, "worker", as_csv([person(1)]))
    assert post(admin, f"/admin/imports/{batch.id}/delete") == 303
    assert rows(small, batch.id) == {} and status(small, batch.id) == "DELETED"


def test_only_admins_can_import(client: TestClient, small: Session) -> None:
    login(client, "admin")
    batch = upload(client, "worker", as_csv([person(1)]))
    login(client, "area_manager")
    url = f"/admin/imports/{batch.id}"
    for path in ("/admin/imports", url, f"{url}/report.csv", "/admin/imports/template/worker.csv"):
        assert client.get(path).status_code == 403, path
    for path in ("/admin/imports", url, f"{url}/again", f"{url}/delete"):
        assert post(client, path, kind="worker") == 403, path
    assert imported(small) == 0


def test_templates_pass_their_own_check(admin: TestClient, small: Session) -> None:
    for kind in ("worker", "industry", "owner"):
        content = admin.get(f"/admin/imports/template/{kind}.csv").content
        batch = upload(admin, kind, content)
        assert rows(small, batch.id)[2][0] == "VALID", kind
