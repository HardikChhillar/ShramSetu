import importlib.util
import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import IST, ist_date, utcnow
from app.core.errors import AppError
from app.integrations.faces import SIZE, OpenCvFaces, Vector
from app.modules.allocation.models import Assignment
from app.modules.attendance import register
from app.modules.attendance.models import Punch, RosterEntry
from app.modules.gate import service
from app.modules.gate.models import FaceProfile, GateDevice, GateRefusal
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from app.web import gate as pages
from tests.helpers import csrf, jpeg, login, post
from tests.test_attendance import actor, plant, refused, shift, staff, user  # noqa: F401

DAY = ist_date(utcnow()) - timedelta(days=3)


def at(clock: str, day: date = DAY) -> datetime:
    return datetime.combine(day, time.fromisoformat(clock), IST)


def device_for(session: Session, kind: str, method: str = "") -> tuple[GateDevice, str]:
    hr = actor(session, "hr")
    assert hr.industry_id
    service.choose(session, hr, hr.industry_id, method or kind)
    return service.add_device(session, hr, hr.industry_id, kind, " Main  gate ", utcnow())


def machine(session: Session, source: GateDevice, *sent: tuple[int, datetime]) -> list[str]:
    return service.from_machine(session, source, sent, max(m for _, m in sent) + timedelta(hours=1))


def plan(session: Session, worker_id: int, code: str, start: datetime, end: datetime) -> None:
    session.add(
        RosterEntry(
            area_id=1, worker_id=worker_id, shift_id=shift(session, code).id, work_date=DAY,
            starts_at=start, ends_at=end,
        )
    )  # fmt: skip
    session.commit()


def roster(session: Session, worker_id: int) -> list[tuple[date, str | None, str | None]]:
    session.expire_all()
    rows = session.scalars(
        select(RosterEntry).where(RosterEntry.worker_id == worker_id).order_by(RosterEntry.id)
    )

    def clock(moment: datetime | None) -> str | None:
        return f"{moment.astimezone(IST):%H:%M}" if moment else None

    return [(r.work_date, clock(r.in_at), clock(r.out_at)) for r in rows]


# --- what a company chose


def test_a_company_chooses_and_adds_a_device(client: TestClient, plant: Session) -> None:  # noqa: F811
    login(client, "hr")
    own = user(plant, "hr").industry_id
    page = f"/gates/{own}"
    assert client.get("/gates").status_code == 200
    assert post(client, page, action="device", kind="FACE", name="Gate") == 400  # choose first
    assert post(client, page, action="method", method="MAGIC") == 400
    assert post(client, page, action="method", method="BOTH") == 303
    form = {"csrf_token": csrf(client), "action": "device", "kind": "FACE", "name": "Gate 1"}
    shown = client.post(page, data=form)
    key = shown.text.split('key-text">')[1].split("<")[0]
    assert len(key) == 23 and key not in client.get("/gates").text  # only once
    assert client.get(f"{page}/people").status_code == 200
    # another company
    other = plant.scalars(select(Industry.id).where(Industry.id != own)).first()
    assert post(client, f"/gates/{other}", action="method", method="FACE") == 404
    assert client.get(f"/gates/{other}/people").status_code == 404
    sample = plant.scalars(select(GateDevice).where(GateDevice.industry_id != own)).one()
    assert post(client, f"/gate-devices/{sample.id}/stop") == 404
    for role in ("worker", "owner", "payroll"):
        login(client, role)
        assert client.get("/gates").status_code == 403
        assert post(client, page, action="method", method="SHEET") == 403
    # the tablet: no login, only the key
    client.cookies.clear()
    assert client.get("/gate").status_code == 200
    assert client.post("/gate", data={"key": "WRONG"}).status_code == 401
    assert client.post("/gate", data={"key": key.lower()}).status_code == 200
    assert 'id="camera"' in client.get("/gate").text
    assert client.get("/workers", follow_redirects=False).headers["location"] == "/login"
    # stopping works at once
    kept = dict(client.cookies)
    device = plant.scalars(select(GateDevice).where(GateDevice.name == "Gate 1")).one()
    login(client, "hr")
    assert post(client, f"/gate-devices/{device.id}/stop") == 303
    client.cookies.clear()
    answer = client.post("/api/v1/gate/face", cookies=kept)
    assert (answer.status_code, answer.json()["error"]["code"]) == (401, "gate_key")


def test_a_device_stops_when_the_company_chooses_another_way(plant: Session) -> None:  # noqa: F811
    device, key = device_for(plant, "FINGERPRINT")
    assert service.device(plant, key, "FINGERPRINT").id == device.id
    refused("gate_key", service.device, plant, key, "FACE")
    refused("gate_key", service.device, plant, None, "FACE")
    service.choose(plant, actor(plant, "hr"), device.industry_id, "FACE")
    refused("gate_off", service.device, plant, key, "FINGERPRINT")
    service.choose(plant, actor(plant, "hr"), device.industry_id, "BOTH")
    assert service.device(plant, key, "FINGERPRINT").id == device.id


# --- punches


def test_first_is_in_and_last_is_out(plant: Session) -> None:  # noqa: F811
    source, _ = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    # Nobody planned this person: the nearest shift is taken.
    assert machine(plant, source, (me, at("05:50"))) == ["IN"]
    assert plant.scalars(select(RosterEntry.shift_id)).one() == shift(plant, "A").id
    assert machine(plant, source, (me, at("05:52")), (me, at("05:50"))) == ["SAME", "SAME"]
    assert machine(plant, source, (me, at("10:00")), (me, at("14:10"))) == ["OUT", "OUT"]
    assert machine(plant, source, (me, at("10:00"))) == ["SAME"]
    assert roster(plant, me) == [(DAY, "05:50", "14:10")]
    assert plant.scalar(select(func.count()).select_from(Punch)) == 2
    # The sheet is filled in from it, and HR still sends it.
    sheet = register.open_sheet(plant, actor(plant, "hr"), shift(plant).id, DAY, 1, utcnow())
    assert [r.mark.status for r in sheet.rows if r.worker.id == me and r.mark] == ["PRESENT"]
    assert sheet.sheet is None


def test_punches_that_arrive_late_and_in_any_order(plant: Session) -> None:  # noqa: F811
    source, _ = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    plan(plant, me, "A", at("06:00"), at("14:00"))
    moments = ["14:05", "05:55", "09:30"]
    for clock in moments:
        machine(plant, source, (me, at(clock)))
    assert roster(plant, me) == [(DAY, "05:55", "14:05")]


def test_a_night_shift_belongs_to_the_day_it_starts(plant: Session) -> None:  # noqa: F811
    source, _ = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    after = DAY + timedelta(days=1)
    assert machine(plant, source, (me, at("21:45")), (me, at("06:10", after))) == ["IN", "OUT"]
    assert machine(plant, source, (me, at("21:50", after))) == ["IN"]
    assert roster(plant, me) == [(DAY, "21:45", "06:10"), (after, "21:50", None)]


def test_refused_punches_are_kept_for_hr(plant: Session) -> None:  # noqa: F811
    source, _ = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    stranger = plant.scalars(
        select(Worker.id).where(Worker.id.not_in(staff(plant)), Worker.status == "VERIFIED")
    ).first()
    assert stranger
    now = at("08:00")
    sent = [
        (stranger, at("07:59")),
        (999_999, at("07:58")),
        (me, now + timedelta(minutes=6)),
        (me, now - timedelta(days=8)),
        (me, at("07:57")),
    ]
    expected = ["not_at_industry", "not_at_industry", "clock_wrong", "punch_old", "IN"]
    assert service.from_machine(plant, source, sent, now) == expected
    assert service.from_machine(plant, source, sent[:2], now) == expected[:2]  # again
    assert plant.scalar(select(func.count()).select_from(GateRefusal)) == 2
    page = service.overview(plant, actor(plant, "hr"), source.industry_id, now)
    assert [r.worker for r in page.refused] == [None, None]  # never the name of a stranger


def test_someone_planned_for_another_shift_is_refused(plant: Session) -> None:  # noqa: F811
    source, _ = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    plan(plant, me, "C", at("22:00"), at("06:00", DAY + timedelta(days=1)))
    assert machine(plant, source, (me, at("06:00"))) == ["other_shift"]
    assert machine(plant, source, (me, at("21:59"))) == ["IN"]


def test_two_gates_at_the_same_moment(plant: Session) -> None:  # noqa: F811
    from app.core.db import get_engine

    source, _ = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    results: list[str] = []

    def go() -> None:
        with Session(get_engine(), expire_on_commit=False) as own:
            found = own.get(GateDevice, source.id)
            assert found
            results.extend(machine(own, found, (me, at("05:58"))))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["IN", "SAME", "SAME", "SAME"]
    assert roster(plant, me) == [(DAY, "05:58", None)]


def test_the_machine_api(client: TestClient, plant: Session) -> None:  # noqa: F811
    _, key = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    client.cookies.clear()
    url, now = "/api/v1/gate/punches", utcnow()
    body = {"punches": [{"number": 999_999, "at": now.isoformat()}]}
    assert client.post(url, json=body).status_code == 401
    head = {"Authorization": f"Bearer {key}"}
    assert client.post(url, json=body, headers=head).json() == {"results": ["not_at_industry"]}
    naive = {"punches": [{"number": me, "at": "2026-12-27T08:00:00"}]}  # no time zone: refused
    assert client.post(url, json=naive, headers=head).status_code == 422
    assert (
        client.post(url, json={"punches": body["punches"] * 201}, headers=head).status_code == 422
    )


# --- faces


class FakeFaces:
    """The side of the picture says who it is; the last digit how clear the picture is."""

    def read(self, photo: bytes) -> Vector:
        start = photo.index(b"\xff\xc0") + 5
        side = int.from_bytes(photo[start : start + 2])
        if side == 1:
            raise AppError("no_face")
        person, blur = divmod(side, 10)
        vector = np.zeros(SIZE, np.float32)
        likeness = 1 - blur / 10
        vector[person], vector[person + 64] = likeness, (1 - likeness**2) ** 0.5
        return vector


@pytest.fixture
def faces(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeFaces]:
    reader = FakeFaces()
    monkeypatch.setattr(pages, "get_face_reader", lambda: reader)
    monkeypatch.setattr("app.modules.gate.router.get_face_reader", lambda: reader)
    yield reader


def save(session: Session, worker_id: int, side: int, two_people: bool = False) -> None:
    who = actor(session, "area_manager")
    photo = jpeg(side)
    service.register_face(session, who, worker_id, True, two_people, photo, FakeFaces(), utcnow())


def test_a_face_is_saved_only_with_agreement(
    client: TestClient,
    plant: Session,  # noqa: F811
    faces: FakeFaces,
) -> None:
    me, other, *_ = staff(plant)
    page = f"/workers/{me}/face"
    login(client, "area_manager")
    assert "सहमत होना ज़रूरी नहीं है" in client.get(page).text
    form = {"csrf_token": csrf(client), "action": "save"}
    photo = {"photo": ("a.jpg", jpeg(20), "image/jpeg")}
    assert client.post(page, data=form, files=photo).status_code == 400
    form["agreed"] = "true"
    assert client.post(page, data=form).status_code == 400  # no photo
    bad = {"photo": ("a.jpg", b"GIF89a", "image/jpeg")}
    assert client.post(page, data=form, files=bad).status_code == 400
    huge = {"photo": ("a.jpg", jpeg(2001), "image/jpeg")}
    assert client.post(page, data=form, files=huge).status_code == 400
    assert client.post(page, data=form, files=photo, follow_redirects=False).status_code == 303
    kept = plant.scalars(select(FaceProfile)).one()
    assert (kept.worker_id, len(kept.vector), kept.notice) == (me, 512, service.FACE_NOTICE)
    # The same face for a second worker: enrolled twice, or twins.
    twin = f"/workers/{other}/face"
    assert client.post(twin, data=form, files=photo).status_code == 409
    form["two_people"] = "true"
    assert client.post(twin, data=form, files=photo, follow_redirects=False).status_code == 303
    # What is in the audit log says that it happened, never the numbers.
    logged = plant.scalars(select(AuditLog).where(AuditLog.action.like("face%"))).all()
    assert [entry.action for entry in logged] == ["face_added"] * 2
    assert all(set(e.changes) == {"notice", "looks_like_another"} for e in logged)
    for role in ("hr", "payroll", "owner", "worker"):
        login(client, role)
        assert client.get(page).status_code == 403
        assert post(client, page, action="delete") == 403
    # The worker deletes it alone, and only their own.
    assert client.get("/me/face").status_code == 200
    assert post(client, "/me/face") == 303
    plant.expire_all()
    assert plant.scalars(select(FaceProfile.worker_id)).all() == [other]


def test_an_unchecked_worker_has_no_face(plant: Session) -> None:  # noqa: F811
    waiting = plant.scalars(select(Worker.id).where(Worker.status == "PENDING")).first()
    assert waiting
    refused("not_verified", save, plant, waiting, 20)


def test_taking_back_consent_deletes_the_face(client: TestClient, plant: Session) -> None:  # noqa: F811
    me, *_ = staff(plant)
    save(plant, me, 20)
    login(client, "worker")
    assert post(client, "/me/withdraw") == 303
    assert plant.scalar(select(func.count()).select_from(FaceProfile)) == 0


def test_the_tablet_recognises_people(
    client: TestClient,
    plant: Session,  # noqa: F811
    faces: FakeFaces,
) -> None:
    _, key = device_for(plant, "FACE")
    me, other, third, *_ = staff(plant)
    save(plant, me, 20)
    save(plant, other, 34)  # not a clear picture
    client.cookies.clear()
    client.post("/gate", data={"key": key})

    def show(side: int, **more: Any) -> tuple[int, str]:
        files = {"photo": ("a.jpg", jpeg(side), "image/jpeg")}
        found = client.post("/api/v1/gate/face", files=files, data=more)
        body = found.json()
        return found.status_code, body.get("kind") or body["error"]["code"]

    name = plant.get(Worker, me)
    assert name
    assert show(1) == (400, "no_face")
    assert show(50) == (409, "face_unknown")
    assert show(26) == (409, "face_unknown")  # 0.4: too little to search with
    assert show(26, number=me) == (200, "IN")  # but enough beside the number
    assert show(20) == (200, "SAME")
    assert show(30, number=me) == (409, "face_other")  # a friend with my number
    assert show(20, number=third) == (409, "face_missing")
    assert show(20, number=999_999) == (409, "number_unknown")
    # Two people who look nearly the same: ask, never guess.
    save(plant, third, 20, two_people=True)
    assert show(20) == (409, "face_unsure")
    assert show(20, number=me) == (200, "SAME")


def test_faces_of_people_who_left_are_deleted(plant: Session) -> None:  # noqa: F811
    me, other, *_ = staff(plant)
    save(plant, me, 20)
    save(plant, other, 30)
    today = ist_date(utcnow())
    job = plant.scalars(select(Assignment).where(Assignment.worker_id == other)).one()
    job.start_date, job.end_date = today - timedelta(days=90), today
    job.end_reason = "LEFT"
    plant.commit()
    later = utcnow() + timedelta(days=30)
    service.clean_up(plant, later)
    assert plant.scalar(select(func.count()).select_from(FaceProfile)) == 2
    service.clean_up(plant, later + timedelta(days=2))
    assert plant.scalars(select(FaceProfile.worker_id)).all() == [me]
    plant.execute(delete(FaceProfile))


MODELS = Path("models")


@pytest.mark.skipif(not (MODELS / "face_recognition_sface_2021dec.onnx").exists(), reason="models")
def test_the_real_engine_refuses_a_picture_without_a_face() -> None:
    import cv2

    engine = OpenCvFaces(MODELS)
    empty = cv2.imencode(".jpg", np.full((480, 640, 3), 128, np.uint8))[1].tobytes()
    refused("no_face", engine.read, empty)
    refused("photo_invalid", engine.read, jpeg(20))
    # A drawing in the place of a face still gives 128 numbers of length 1.
    crop = np.random.default_rng(1).integers(0, 255, (112, 112, 3), np.uint8)
    assert engine.recogniser.feature(crop).shape == (1, SIZE)


# --- the program beside a fingerprint machine


def bridge() -> Any:
    spec = importlib.util.spec_from_file_location("gate_bridge", "scripts/gate_bridge.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_bridge_reads_a_machine_and_loses_nothing(
    client: TestClient,
    plant: Session,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program = bridge()
    _, key = device_for(plant, "FINGERPRINT")
    me, *_ = staff(plant)
    client.cookies.clear()
    store = program.Store(tmp_path / "punches.db")
    server = ThreadingHTTPServer(("127.0.0.1", 0), program.handler(store, "ABC1"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/iclock"

    def ask(path: str, body: str | None = None) -> str:
        data = body.encode() if body is not None else None
        with urllib.request.urlopen(base + path, data, timeout=5) as found:  # noqa: S310
            return str(found.read().decode())

    today = ist_date(utcnow())
    try:
        assert "Realtime=1" in ask("/cdata?SN=ABC1&options=all")
        assert ask("/getrequest?SN=ABC1") == "OK"
        with pytest.raises(urllib.error.HTTPError):
            ask("/cdata?SN=OTHER&table=ATTLOG", f"{me}\t{today} 00:00:01\t0\t1")
        yesterday = today - timedelta(days=1)
        lines = f"{me}\t{yesterday} 06:01:00\t0\t1\t0\n{me}\t{yesterday} 14:03:00\t1\t1\nrubbish\n"
        assert ask("/cdata?SN=ABC1&table=ATTLOG&Stamp=1", lines) == "OK: 3"
        assert ask("/cdata?SN=ABC1&table=ATTLOG&Stamp=1", lines) == "OK: 3"  # sent again
        ask("/cdata?SN=ABC1&table=OPERLOG", "FP PIN=1\tFID=1\tTMP=abcdef")  # a fingerprint
    finally:
        server.shutdown()
        server.server_close()
    assert b"abcdef" not in (tmp_path / "punches.db").read_bytes()
    items = store.waiting()
    assert [number for number, _ in items] == [me, me]

    # No network at first, then the real app.
    stop = threading.Event()
    calls = []

    def flaky(server: str, given: str, batch: list[tuple[int, str]]) -> list[str]:
        calls.append(len(batch))
        if len(calls) == 1:
            raise OSError
        body = {"punches": [{"number": n, "at": at} for n, at in batch]}
        found = client.post(
            "/api/v1/gate/punches", json=body, headers={"Authorization": f"Bearer {given}"}
        )
        stop.set()
        return list(json.loads(found.text)["results"])

    monkeypatch.setattr(program, "send", flaky)
    monkeypatch.setattr(stop, "wait", lambda seconds: None)
    program.keep_sending(store, "https://x", key, stop)
    assert calls == [2, 2] and store.waiting() == []
    assert roster(plant, me) == [(yesterday, "06:01", "14:03")]
