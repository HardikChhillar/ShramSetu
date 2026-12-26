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

from app.core.clock import IST, ist_date, utcnow
from app.core.db import get_engine
from app.core.errors import AppError
from app.core.permissions import Actor
from app.modules.allocation.models import Assignment
from app.modules.attendance import register
from app.modules.attendance.models import (
    Attendance,
    AttendanceCorrection,
    AttendanceDispute,
    AttendanceSheet,
    RosterEntry,
    Shift,
)
from app.modules.attendance.register import Mark
from app.modules.auth.models import User
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from tests.conftest import MemorySms
from tests.helpers import PHONES, csrf, login, post
from tests.test_imports import as_csv
from tests.test_permissions import elsewhere  # noqa: F401

DAY = ist_date(utcnow()) - timedelta(days=5)
HEAD = ["Worker Code", "Date", "Shift", "Status", "Overtime Hours"]


def user(session: Session, role: str) -> User:
    return session.scalars(select(User).where(User.phone == PHONES[role])).one()


def actor(session: Session, role: str) -> Actor:
    found = user(session, role)
    areas = frozenset({1}) if role == "area_manager" else frozenset()
    return Actor(
        user_id=found.id,
        name="x",
        role=role,  # type: ignore[arg-type]
        area_ids=areas,
        industry_id=found.industry_id,
        worker_id=found.worker_id,
    )


@pytest.fixture
def plant(small: Session) -> Session:
    """The demo industry with nothing entered and nobody planned."""
    names = "attendance_correction, attendance_dispute, attendance, attendance_sheet"
    small.execute(text(f"TRUNCATE {names}, punch, roster_entry RESTART IDENTITY"))
    small.commit()
    return small


def shift(session: Session, code: str = "A") -> Shift:
    industry = user(session, "hr").industry_id
    query = select(Shift).where(Shift.industry_id == industry, Shift.code == code)
    return session.scalars(query).one()


def staff(session: Session) -> list[int]:
    """People of the demo industry; the demo worker comes first."""
    query = select(Assignment.worker_id).where(
        Assignment.industry_id == user(session, "hr").industry_id
    )
    return sorted(session.scalars(query))


def url(session: Session, code: str = "A", day: date = DAY) -> str:
    return f"/attendance/{shift(session, code).id}/{day}"


def fill(session: Session, marks: dict[int, str], code: str = "A", day: date = DAY) -> None:
    given = {worker: Mark(status) for worker, status in marks.items()}
    register.send(
        session, actor(session, "hr"), shift(session, code).id, day, dict(given), utcnow()
    )


def current(session: Session, code: str = "A", day: date = DAY) -> AttendanceSheet:
    session.expire_all()
    return session.scalars(
        select(AttendanceSheet).where(
            AttendanceSheet.shift_id == shift(session, code).id, AttendanceSheet.work_date == day
        )
    ).one()


def approved(session: Session, marks: dict[int, str], day: date = DAY) -> AttendanceSheet:
    fill(session, marks, day=day)
    sheet = current(session, day=day)
    who = actor(session, "area_manager")
    assert register.approve(session, who, {sheet.id: sheet.version}, utcnow()) == (1, None)
    return current(session, day=day)


def mark_of(session: Session, worker_id: int, day: date = DAY) -> Attendance | None:
    session.expire_all()
    return session.scalar(
        select(Attendance).where(Attendance.worker_id == worker_id, Attendance.work_date == day)
    )


def refused(code: str, call: Any, *args: Any) -> None:
    with pytest.raises(AppError) as error:
        call(*args)
    assert error.value.code == code


def test_from_entry_to_correction(client: TestClient, plant: Session, sms: MemorySms) -> None:
    me, other, *_ = staff(plant)
    page = url(plant)
    login(client, "hr")
    assert client.get("/attendance").status_code == 200
    assert client.get(page).status_code == 200
    marks = {f"m-{me}": "ABSENT", f"m-{other}": "PRESENT", f"o-{other}": "1.5"}
    assert post(client, page, action="send", **marks) == 303
    assert post(client, page, action="send", **marks) == 303  # a repeated tap
    assert plant.scalar(select(func.count(Attendance.id))) == 2
    sheet = current(plant)
    seen = {"sheet": sheet.id, "version": sheet.version}
    assert post(client, page, action="approve", **seen) == 403
    assert post(client, page, action="send_back", reason="x", **seen) == 403

    login(client, "area_manager")
    assert "Aravali" in client.get("/attendance/queue").text
    assert post(client, page, action="send_back", reason=" ", **seen) == 400
    assert post(client, page, action="send_back", reason="Check overtime", **seen) == 303
    assert post(client, page, action="approve", **seen) == 409

    login(client, "hr")
    assert "Check overtime" in client.get(page).text
    assert post(client, page, action="send", **{**marks, f"o-{other}": "1"}) == 303
    login(client, "area_manager")
    assert post(client, page, action="approve", **seen) == 409  # changed since it was seen
    sheet = current(plant)
    ticked = f"{sheet.id}:{sheet.version}"
    assert post(client, "/attendance/queue", sheets=[ticked]) == 200
    assert current(plant).status == "APPROVED"
    assert post(client, "/attendance/queue", sheets=[ticked]) == 409

    login(client, "hr")
    assert post(client, page, action="send", **marks) == 409  # locked

    login(client, "worker")
    assert client.get("/my-days").status_code == 200
    assert client.get(f"/my-days/{DAY}").status_code == 200
    assert post(client, f"/my-days/{DAY}", claim="ABSENT") == 400  # that is what it says
    assert post(client, f"/my-days/{DAY}", claim="PRESENT", note="1234 5678 9012") == 303
    assert post(client, f"/my-days/{DAY}", claim="PRESENT") == 303  # a repeated tap
    dispute = plant.scalars(select(AttendanceDispute)).one()
    assert "9012" not in dispute.note

    login(client, "area_manager")
    assert "/attendance/day/" in client.get("/disputes").text
    one = f"/attendance/day/{me}/{DAY}"
    assert client.get(one).status_code == 200
    sms.sent.clear()
    assert post(client, one, action="accept", status="PRESENT", reason="") == 400
    assert post(client, one, action="accept", status="PRESENT", reason="Gate book") == 303
    assert post(client, one, action="refuse", reason="Late") == 409
    assert [phone for phone, _ in sms.sent] == [PHONES["worker"]]
    changed = mark_of(plant, me)
    assert changed and changed.status == "PRESENT" and changed.corrected_at
    record = plant.scalars(select(AttendanceCorrection)).one()
    assert (record.old_status, record.status, record.reason) == ("ABSENT", "PRESENT", "Gate book")
    login(client, "worker")
    assert "Gate book" in client.get(f"/my-days/{DAY}").text


def test_who_may_do_what(
    client: TestClient,
    plant: Session,
    elsewhere: RosterEntry,  # noqa: F811
) -> None:
    me, other, *_ = staff(plant)
    approved(plant, {me: "PRESENT", other: "PRESENT"})
    far = f"/attendance/{elsewhere.shift_id}/{DAY}"
    stranger = f"/attendance/day/{elsewhere.worker_id}/{DAY}"
    for role in ("hr", "area_manager"):
        login(client, role)
        assert client.get(far).status_code == 404
        assert post(client, far, action="send", **{f"m-{other}": "PRESENT"}) == 404
        assert client.get(stranger).status_code == 404
        assert client.get(f"/attendance/day/{other}/{DAY}").status_code == 200
    login(client, "hr")
    assert client.get("/disputes").status_code == 403
    assert client.get("/attendance/queue").status_code == 403
    correct = {"action": "correct", "status": "ABSENT", "reason": "x"}
    assert post(client, f"/attendance/day/{other}/{DAY}", **correct) == 403
    another = plant.scalars(
        select(Industry.id).where(Industry.id != user(plant, "hr").industry_id)
    ).first()
    times = {"code": "A", "start": "06:00", "end": "14:00"}
    assert post(client, "/attendance", industry_id=another, **times) in (403, 404)
    for role in ("worker", "owner", "payroll"):
        login(client, role)
        for page in ("/attendance", "/attendance/queue", "/attendance/upload", "/disputes"):
            assert client.get(page).status_code == 403, (role, page)
        assert client.get(f"/attendance/day/{other}/{DAY}").status_code == 403
        assert post(client, url(plant), action="send", **{f"m-{other}": "ABSENT"}) in (403, 404)
        if role != "worker":
            assert client.get("/my-days").status_code == 403
            assert client.get(f"/my-days/{DAY}").status_code == 403


def test_hr_never_sees_a_dispute(client: TestClient, plant: Session) -> None:
    me, *_ = staff(plant)
    approved(plant, {me: "ABSENT"})
    register.dispute(plant, actor(plant, "worker"), DAY, "PRESENT", "Secret words", utcnow())
    page = f"/attendance/day/{me}/{DAY}"
    login(client, "area_manager")
    assert "Secret words" in client.get(page).text
    login(client, "hr")
    assert "Secret words" not in client.get(page).text


def test_rules_of_a_sheet(plant: Session, elsewhere: RosterEntry) -> None:  # noqa: F811
    me, other, *_ = staff(plant)
    hr, manager = actor(plant, "hr"), actor(plant, "area_manager")
    a, now = shift(plant), utcnow()
    present: dict[int, Mark | None] = {me: Mark("PRESENT")}
    refused("not_at_industry", register.send, plant, hr, a.id, DAY,
            {elsewhere.worker_id: Mark("PRESENT")}, now)  # fmt: skip
    refused("marks_needed", register.send, plant, hr, a.id, DAY, {}, now)
    assert plant.scalar(select(func.count(AttendanceSheet.id))) == 0
    future = ist_date(now) + timedelta(days=1)
    refused("day_not_started", register.send, plant, hr, a.id, future, present, now)
    old = ist_date(now) - timedelta(days=63)
    refused("day_too_old", register.send, plant, hr, a.id, old, present, now)
    fill(plant, {me: "PRESENT"})
    refused("marked_elsewhere", register.send, plant, hr, shift(plant, "B").id, DAY, present, now)
    assert (found := mark_of(plant, me)) and found.sheet_id == current(plant).id
    # Taken off one shift, the person can be entered on the other.
    register.send(plant, hr, a.id, DAY, {me: None, other: Mark("PRESENT")}, now)
    fill(plant, {me: "PRESENT"}, "B")

    register.send(plant, manager, a.id, DAY, {other: Mark("PRESENT")}, now)
    sheet = current(plant)
    chosen = {sheet.id: sheet.version}
    assert register.approve(plant, manager, chosen, now) == (0, "own_sheet")
    assert register.approve(plant, actor(plant, "admin"), chosen, now) == (1, None)


@pytest.mark.parametrize(
    ("status", "overtime", "code"),
    [
        ("SICK", "", "mark_invalid"),
        ("PRESENT", "-1", "overtime_invalid"),
        ("PRESENT", "1.25", "overtime_invalid"),
        ("PRESENT", "12.5", "overtime_invalid"),
        ("PRESENT", "NaN", "overtime_invalid"),
        ("ABSENT", "2", "overtime_absent"),
    ],
)
def test_marks(status: str, overtime: str, code: str) -> None:
    refused(code, register.mark, status, overtime)
    assert register.mark("PRESENT", " 2.5 ") == Mark("PRESENT", Decimal("2.5"))


def test_planned_people_must_be_marked(plant: Session) -> None:
    me, other, *_ = staff(plant)
    a = shift(plant)
    start = datetime.combine(DAY, a.start_time, IST)
    for worker in (me, other):
        plant.add(
            RosterEntry(
                area_id=a.area_id,
                worker_id=worker,
                shift_id=a.id,
                work_date=DAY,
                starts_at=start,
                ends_at=start + timedelta(hours=8),
            )
        )
    plant.commit()
    fill(plant, {me: "PRESENT"})
    sheet, manager = current(plant), actor(plant, "area_manager")
    seen = register.open_sheet(plant, manager, a.id, DAY, 1, utcnow())
    assert seen.unmarked == 1 and {r.worker.id for r in seen.rows if not r.extra} == {me, other}
    chosen = {sheet.id: sheet.version}
    assert register.approve(plant, manager, chosen, utcnow()) == (0, "people_unmarked")


def test_someone_whose_job_was_ended(plant: Session) -> None:
    me, other, *_ = staff(plant)
    fill(plant, {me: "PRESENT", other: "PRESENT"})
    plant.execute(
        update(Assignment)
        .where(Assignment.worker_id == other)
        .values(end_date=DAY - timedelta(days=1), end_reason="LEFT")
    )
    plant.commit()
    sheet, manager = current(plant), actor(plant, "area_manager")
    result = register.approve(plant, manager, {sheet.id: sheet.version}, utcnow())
    assert result == (0, "people_left")
    fill(plant, {me: "PRESENT"})
    assert mark_of(plant, other) is None
    sheet = current(plant)
    assert register.approve(plant, manager, {sheet.id: sheet.version}, utcnow()) == (1, None)


def test_dispute_time_limits(plant: Session) -> None:
    me, *_ = staff(plant)
    worker, now = actor(plant, "worker"), utcnow()
    today = ist_date(now)
    fill(plant, {me: "ABSENT"})
    refused("not_approved_yet", register.dispute, plant, worker, DAY, "PRESENT", "", now)
    approved(plant, {me: "ABSENT"})
    late = now + timedelta(days=7, minutes=1)
    refused("dispute_too_late", register.dispute, plant, worker, DAY, "PRESENT", "", late)
    # A correction starts the seven days again.
    manager = actor(plant, "area_manager")
    register.correct(plant, manager, me, DAY, Mark("HALF_DAY"), None, "Gate book", late)
    register.dispute(plant, worker, DAY, "PRESENT", "", late + timedelta(days=6))
    # A day that nobody entered can be reported for a month.
    refused("not_approved_yet", register.dispute, plant, worker, today, "PRESENT", "", now)
    long_ago = today - timedelta(days=32)
    refused("dispute_too_late", register.dispute, plant, worker, long_ago, "PRESENT", "", now)
    missing = today - timedelta(days=31)
    refused("claim_needed", register.dispute, plant, worker, missing, "", "", now)
    register.dispute(plant, worker, missing, "PRESENT", "", now)
    assert plant.scalar(select(func.count(AttendanceDispute.id))) == 2


def test_add_a_missing_day(client: TestClient, plant: Session, sms: MemorySms) -> None:
    me, other, *_ = staff(plant)
    register.dispute(plant, actor(plant, "worker"), DAY, "PRESENT", "", utcnow())
    login(client, "area_manager")
    page = f"/attendance/day/{me}/{DAY}"
    add = {"action": "accept", "status": "PRESENT", "reason": "x", "shift_id": shift(plant).id}
    assert post(client, page, **add) == 409  # the sheet is not approved yet
    approved(plant, {other: "PRESENT"})
    assert client.get(page).status_code == 200
    assert post(client, page, **add) == 303
    assert (found := mark_of(plant, me)) and found.status == "PRESENT"
    record = plant.scalars(select(AttendanceCorrection)).one()
    assert record.old_status is None


def test_database_guards_approved_days(plant: Session) -> None:
    me, other, *_ = staff(plant)
    sheet = approved(plant, {me: "PRESENT"})
    row = mark_of(plant, me)
    assert row
    job = plant.scalars(select(Assignment.id).where(Assignment.worker_id == other)).one()
    row_two = {
        "area_id": 1,
        "sheet_id": sheet.id,
        "worker_id": other,
        "assignment_id": job,
        "work_date": DAY,
        "status": "PRESENT",
        "overtime": 0,
    }
    for statement in (
        update(Attendance).where(Attendance.id == row.id).values(status="ABSENT"),
        delete(Attendance).where(Attendance.id == row.id),
        insert(Attendance).values(row_two),
    ):
        with pytest.raises(DBAPIError, match="only through a correction"):
            plant.execute(statement)
        plant.rollback()
    manager = actor(plant, "area_manager")
    refused("nothing_changed", register.correct, plant, manager, me, DAY,
            Mark("PRESENT"), None, "x", utcnow())  # fmt: skip
    plant.rollback()
    register.correct(plant, manager, me, DAY, Mark("ABSENT"), None, "x", utcnow())
    with pytest.raises(DBAPIError, match="append-only"):
        plant.execute(delete(AttendanceCorrection))
    plant.rollback()


def test_upload(client: TestClient, plant: Session) -> None:
    me, other, *_ = staff(plant)
    codes = {w.id: w.code for w in plant.scalars(select(Worker).where(Worker.id.in_([me, other])))}
    before = DAY - timedelta(days=1)
    login(client, "hr")
    industry = user(plant, "hr").industry_id

    def send(lines: list[list[str]], name: str = "a.csv", content: bytes = b"") -> tuple[int, str]:
        response = client.post(
            "/attendance/upload",
            data={"csrf_token": csrf(client), "industry_id": industry},
            files={"file": (name, content or as_csv(lines, HEAD))},
        )
        return response.status_code, response.text

    good = [
        [codes[me], DAY.strftime("%d/%m/%Y"), "a", "P", "2"],
        [codes[other], DAY.strftime("%d/%m/%Y"), "B", "Half Day", ""],
        [codes[me], before.strftime("%d/%m/%Y"), "A", "absent", ""],
    ]
    status, page = send([*good, ["NOBODY", good[0][1], "A", "P", ""], good[0]])
    assert status == 400 and len(re.findall(r"<li><b>", page)) == 2
    assert plant.scalar(select(func.count(Attendance.id))) == 0  # all or nothing
    assert send(good)[0] == 200
    assert send(good)[0] == 200
    assert plant.scalar(select(func.count(Attendance.id))) == 3
    assert (row := mark_of(plant, me)) and row.overtime == 2
    assert current(plant, "B").status == "SUBMITTED"
    assert send([], "a.pdf", b"%PDF")[0] == 400
    assert send([], "a.xlsx", b"not a zip")[0] == 400
    assert client.get("/attendance/template.csv").status_code == 200
    # One approved sheet stops the whole file.
    sheet = current(plant)
    register.approve(plant, actor(plant, "area_manager"), {sheet.id: sheet.version}, utcnow())
    good[1][3] = "P"
    assert send(good)[0] == 409
    assert (row := mark_of(plant, other)) and row.status == "HALF_DAY"


def test_shift_set_up(client: TestClient, plant: Session) -> None:
    login(client, "hr")
    mine = {"industry_id": user(plant, "hr").industry_id, "code": "C"}
    assert post(client, "/attendance", start="22:00", end="22:00", **mine) == 400
    assert post(client, "/attendance", start="21:00", end="05:00", **mine) == 303
    plant.expire_all()
    assert shift(plant, "C").start_time == time(21)


def test_night_shift_belongs_to_the_day_it_starts(plant: Session) -> None:
    me, *_ = staff(plant)
    night = shift(plant, "C")
    start = datetime.combine(DAY, night.start_time, IST)
    hr, marks = actor(plant, "hr"), {me: Mark("PRESENT")}
    soon = start - timedelta(minutes=1)
    refused("day_not_started", register.send, plant, hr, night.id, DAY, marks, soon)
    register.send(plant, hr, night.id, DAY, marks, start + timedelta(hours=5))  # after midnight
    assert (row := mark_of(plant, me)) and row.work_date == DAY


def test_month_and_days_worked(plant: Session) -> None:
    me, *_ = staff(plant)
    first = DAY.replace(day=1)
    approved(plant, {me: "PRESENT"})
    approved(plant, {me: "HALF_DAY"}, DAY - timedelta(days=1))
    approved(plant, {me: "ABSENT"}, DAY - timedelta(days=2))
    fill(plant, {me: "PRESENT"}, day=DAY + timedelta(days=1))
    today = ist_date(utcnow())
    assert register.days_worked(plant, [me], today) == {me: 2}  # approved days with work
    assert register.days_worked(plant, [me], today + timedelta(days=400)) == {}
    month = register.own_month(plant, actor(plant, "worker"), first, utcnow())
    days = {d.work_date: d for d in month.days}
    assert days[DAY].approved and days[DAY].mark
    entered = [d for d in month.days if d.mark and d.approved]
    values = {"PRESENT": Decimal(1), "HALF_DAY": Decimal("0.5")}
    assert month.worked == sum(values.get(d.mark.status, 0) for d in entered if d.mark)


def test_two_people_send_at_once(plant: Session) -> None:
    workers = staff(plant)[:4]
    hr, sheet_shift = actor(plant, "hr"), shift(plant).id
    gate, problems = threading.Barrier(4), []

    def send(worker: int) -> None:
        with Session(get_engine()) as session:
            gate.wait()
            try:
                marks = {worker: Mark("PRESENT")}
                register.send(session, hr, sheet_shift, DAY, marks, utcnow())
            except Exception as exc:
                problems.append(exc)

    threads = [threading.Thread(target=send, args=(w,)) for w in workers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not problems
    assert current(plant).version == 4
    assert plant.scalar(select(func.count(Attendance.id))) == 4


def test_api(client: TestClient, plant: Session) -> None:
    me, *_ = staff(plant)
    path = f"/api/v1/attendance/sheets/{shift(plant).id}/{DAY}"
    body = {"marks": [{"worker_id": me, "status": "ABSENT"}]}
    login(client, "worker")
    assert client.put(path, json=body, headers={"x-csrf-token": csrf(client)}).status_code == 403
    login(client, "hr")
    assert client.put(path, json=body).status_code == 403  # no CSRF token
    assert client.put(path, json=body, headers={"x-csrf-token": csrf(client)}).status_code == 204
    assert client.get("/api/v1/attendance/sheets").status_code == 403
    login(client, "area_manager")
    [sheet] = client.get("/api/v1/attendance/sheets").json()
    chosen = {"sheets": [{"id": sheet["id"], "version": sheet["version"]}]}
    head = {"x-csrf-token": csrf(client)}
    result = client.post("/api/v1/attendance/approve", json=chosen, headers=head)
    assert result.json() == {"approved": 1, "problem": None}
    login(client, "worker")
    head = {"x-csrf-token": csrf(client)}
    dispute = f"/api/v1/attendance/mine/{DAY}/dispute"
    assert client.post(dispute, json={"claim": "PRESENT"}, headers=head).status_code == 204
    month = client.get(f"/api/v1/attendance/mine?month={DAY}").json()
    [day] = [d for d in month["days"] if d["work_date"] == str(DAY)]
    assert (day["status"], day["approved"], day["dispute"]) == ("ABSENT", True, "OPEN")


def test_sample_pages_in_both_languages(client: TestClient, small: Session) -> None:
    """The seed gives a month of days, sheets that wait and a dispute."""
    dispute = small.scalars(select(AttendanceDispute)).one()
    sheet = small.scalars(select(AttendanceSheet).order_by(AttendanceSheet.id)).first()
    job = small.scalars(
        select(Assignment.id).where(Assignment.worker_id == dispute.worker_id)
    ).one()
    assert sheet
    one = f"/attendance/day/{dispute.worker_id}/{dispute.work_date}"
    pages = {
        "area_manager": [
            "/", "/attendance", "/attendance/queue", "/attendance/queue?status=APPROVED",
            "/disputes", one, f"/attendance/{sheet.shift_id}/{sheet.work_date}",
            f"/assignments/{job}",
        ],
        "hr": ["/", "/attendance", "/attendance/upload", one],
        "worker": ["/", "/my-days", f"/my-days/{dispute.work_date}"],
    }  # fmt: skip
    for role, paths in pages.items():
        login(client, role)
        for lang in ("en", "hi"):
            client.get(f"/lang/{lang}")
            for path in paths:
                response = client.get(path)
                assert response.status_code == 200, path
                assert len(response.content) < 200_000
