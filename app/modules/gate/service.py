"""Attendance at a company's gate, by face or fingerprint, as the company has chosen.

A fingerprint is matched inside the machine; only the worker's gate number and the time reach us. A
face is matched here. Either way the result is a punch: it fills in the attendance sheet, which HR
still sends and our staff still approve. So a gate that fails, or someone who does not agree to it,
never costs a day's wage.
"""

import secrets
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
from sqlalchemy.orm import Session

from app.core import audit
from app.core.clock import ist_date
from app.core.crypto import digest
from app.core.errors import AppError, Conflict, LoginRequired, NotFound
from app.core.files import clean_jpeg
from app.core.permissions import Actor
from app.integrations.faces import MAX_SIDE, MODEL, SIZE, FaceReader, Vector
from app.modules.allocation import service as allocation
from app.modules.attendance import punches
from app.modules.gate import repository
from app.modules.gate.models import (
    KINDS,
    METHODS,
    FaceProfile,
    GateDevice,
    GateRefusal,
    GateSetting,
)
from app.modules.industries import service as industries
from app.modules.workers import service as workers
from app.modules.workers.models import Worker

# "draft": the text has not yet been approved by the business.
FACE_NOTICE = "face-draft-1"
ALLOWED: dict[str, tuple[str, ...]] = {
    "SHEET": (), "FACE": ("FACE",), "FINGERPRINT": ("FINGERPRINT",), "BOTH": KINDS,
}  # fmt: skip
# How alike two faces are, from -1 to 1. The makers of the model use 0.363 to compare two photos.
# Searching among thousands needs more, and a clear distance to the second best.
FOUND = 0.50
CLEAR = 0.10
WITH_NUMBER = 0.40  # the worker also typed a number, so only one face is compared
LOOKS_ALIKE = 0.60
PAGE = 100
MAX_DEVICES = 20
REFUSED_SHOWN = timedelta(days=7)
REFUSED_KEPT = timedelta(days=90)
OLDEST_PUNCH = timedelta(days=7)
CLOCK_AHEAD = timedelta(minutes=5)
FACE_KEPT = timedelta(days=30)  # after the last job has ended
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # none that look alike


# --- what a company chose


def method_of(session: Session, industry_id: int) -> str:
    found = repository.setting(session, industry_id)
    return found.method if found else "SHEET"


@dataclass(frozen=True)
class Refused:
    refusal: GateRefusal
    worker: Worker | None


@dataclass(frozen=True)
class Gate:
    industry_id: int
    industry: str
    method: str
    devices: Sequence[GateDevice]
    refused: list[Refused]


def overview(session: Session, actor: Actor, industry_id: int, now: datetime) -> Gate:
    actor.require("hr", "area_manager", "admin")
    industry = industries.get(session, actor, industry_id)
    refused = repository.refusals(session, industry.id, now - REFUSED_SHOWN, 50)
    # A wrong number may belong to someone who works elsewhere: name only our people here.
    here = _people(session, industry.id, now - REFUSED_SHOWN, now)
    known = workers.get_many(session, {r.number for r in refused} & here)
    return Gate(
        industry_id=industry.id,
        industry=industry.name,
        method=method_of(session, industry.id),
        devices=repository.devices(session, industry.id),
        refused=[Refused(r, known.get(r.number)) for r in refused],
    )


def choose(session: Session, actor: Actor, industry_id: int, method: str) -> None:
    actor.require("hr", "area_manager", "admin")
    industry = industries.get(session, actor, industry_id)
    if method not in METHODS:
        raise AppError("request_failed")
    found = repository.setting(session, industry.id)
    if found is None:
        found = GateSetting(industry_id=industry.id, area_id=industry.area_id)
        session.add(found)
    found.method = method
    session.commit()


def _clean_key(key: str) -> str:
    return "".join(c for c in key.upper() if c in LETTERS)


def add_device(
    session: Session, actor: Actor, industry_id: int, kind: str, name: str, now: datetime
) -> tuple[GateDevice, str]:
    """The device and its key. The key is shown once: we keep only its fingerprint (a hash)."""
    actor.require("hr", "area_manager", "admin")
    industry = industries.get(session, actor, industry_id)
    name = " ".join(name.split())[:60]
    if not name:
        raise AppError("name_needed")
    if kind not in ALLOWED[method_of(session, industry.id)]:
        raise AppError("method_first")
    if len(repository.devices(session, industry.id)) >= MAX_DEVICES:
        raise Conflict("too_many_devices")
    key = "".join(secrets.choice(LETTERS) for _ in range(20))
    device = GateDevice(
        area_id=industry.area_id,
        industry_id=industry.id,
        kind=kind,
        name=name,
        key_hash=digest(key),
        created_by=actor.user_id,
        created_at=now,
    )
    session.add(device)
    session.commit()
    return device, "-".join(key[n : n + 5] for n in range(0, 20, 5))


def stop_device(session: Session, actor: Actor, device_id: int, now: datetime) -> int:
    """The key stops working at once. Returns the company."""
    actor.require("hr", "area_manager", "admin")
    device = session.get(GateDevice, device_id, with_for_update=True)
    if device is None or device.industry_id not in industries.choices(session, actor):
        raise NotFound("device_not_found")
    device.stopped_at = device.stopped_at or now
    session.commit()
    return device.industry_id


@dataclass(frozen=True)
class GatePerson:
    worker: Worker
    has_face: bool


def people(
    session: Session, actor: Actor, industry_id: int, page: int, now: datetime
) -> tuple[str, list[GatePerson], bool]:
    """Gate numbers of everyone who works here, to enter in the machine."""
    actor.require("hr", "area_manager", "admin")
    industry = industries.get(session, actor, industry_id)
    found = workers.get_many(session, _people(session, industry.id, now, now))
    everyone = sorted(found.values(), key=lambda w: (w.full_name, w.code))
    shown = everyone[(page - 1) * PAGE : page * PAGE]
    faces = repository.with_face(session, [w.id for w in shown])
    return (
        industry.name,
        [GatePerson(w, w.id in faces) for w in shown],
        len(everyone) > page * PAGE,
    )


def _people(session: Session, industry_id: int, first: datetime, last: datetime) -> set[int]:
    jobs = allocation.at_industry(session, industry_id, ist_date(first), ist_date(last))
    return {job.worker_id for job in jobs}


# --- the device


def device(session: Session, key: str | None, kind: str) -> GateDevice:
    """Who is sending. Also refuses when the company has since chosen another way."""
    clean = _clean_key(key or "")
    found = repository.by_key(session, digest(clean)) if len(clean) == 20 else None
    if found is None or found.kind != kind:
        raise LoginRequired("gate_key")
    if kind not in ALLOWED[method_of(session, found.industry_id)]:
        raise LoginRequired("gate_off")
    return found


@dataclass(frozen=True)
class Welcome:
    name: str
    kind: str
    at: datetime


def _count(session: Session, source: GateDevice, worker_id: int, at: datetime) -> punches.Punched:
    return punches.punch(session, source.industry_id, source.area_id, worker_id, at, source.id)


def from_machine(
    session: Session, source: GateDevice, sent: Sequence[tuple[int, datetime]], now: datetime
) -> list[str]:
    """For each punch IN, OUT, SAME, or why it was refused. Sending again changes nothing."""
    results = []
    moments = [at for _, at in sent] or [now]
    here = _people(
        session, source.industry_id, max(min(moments), now - OLDEST_PUNCH) - timedelta(days=1), now
    )
    outcome: dict[tuple[int, datetime], str] = {}
    for number, at in sorted(set(sent), key=lambda item: item[1]):
        try:
            if at > now + CLOCK_AHEAD:
                raise Conflict("clock_wrong")
            if at < now - OLDEST_PUNCH:
                raise Conflict("punch_old")
            if number not in here:
                raise Conflict("not_at_industry")
            outcome[number, at] = _count(session, source, number, at).kind
        except Conflict as exc:
            outcome[number, at] = exc.code
            if exc.code not in ("clock_wrong", "punch_old"):
                repository.refuse(session, source.id, number, at, exc.code)
        # Each on its own: one bad punch must not hold up the others, nor keep people locked.
        session.commit()
    results = [outcome[item] for item in sent]
    return results


def _alike(vector: Vector, others: Mapping[int, bytes]) -> list[tuple[float, int]]:
    """How like each of the others, the most alike first."""
    if not others:
        return []
    table = np.frombuffer(b"".join(others.values()), np.float32).reshape(-1, SIZE)
    scores = table @ vector
    best = np.argsort(-scores)[:2]
    ids = list(others)
    return [(float(scores[n]), ids[n]) for n in best]


def from_face(
    session: Session,
    source: GateDevice,
    photo: bytes | None,
    number: int | None,
    reader: FaceReader,
    now: datetime,
) -> Welcome:
    """Recognise the person in front of the tablet and count them. The photo is not kept."""
    if not photo:
        raise AppError("photo_needed")
    vector = reader.read(clean_jpeg(photo, MAX_SIDE))
    here = _people(session, source.industry_id, now - timedelta(days=1), now)
    if number is not None:
        if number not in here:
            raise Conflict("number_unknown")
        here = {number}
    found = _alike(vector, repository.vectors(session, MODEL, here))
    if number is not None:
        if not found:
            raise Conflict("face_missing")
        if found[0][0] < WITH_NUMBER:
            raise Conflict("face_other")
    elif not found or found[0][0] < FOUND:
        raise Conflict("face_unknown")
    elif len(found) > 1 and found[0][0] - found[1][0] < CLEAR:
        raise Conflict("face_unsure")
    worker_id = found[0][1]
    try:
        counted = _count(session, source, worker_id, now)
    except Conflict as exc:
        repository.refuse(session, source.id, worker_id, now, exc.code)
        session.commit()
        raise
    session.commit()
    name = workers.get_many(session, [worker_id])[worker_id].full_name
    return Welcome(name, counted.kind, counted.at)


# --- a worker's face


@dataclass(frozen=True)
class FaceState:
    worker: Worker
    since: datetime | None


def face_state(session: Session, actor: Actor, worker_id: int) -> FaceState:
    worker = workers.get(session, actor, worker_id)
    found = repository.profile(session, worker.id)
    return FaceState(worker, found.created_at if found else None)


def own_face(session: Session, actor: Actor) -> FaceState | None:
    actor.require("worker")
    worker = workers.own_record(session, actor)
    if worker is None:
        return None
    found = repository.profile(session, worker.id)
    return FaceState(worker, found.created_at if found else None)


def register_face(
    session: Session,
    actor: Actor,
    worker_id: int,
    agreed: bool,
    two_people: bool,
    photo: bytes | None,
    reader: FaceReader,
    now: datetime,
) -> None:
    """Our staff do this with the worker in front of them, so that nobody registers a friend."""
    worker = workers.get(session, actor, worker_id, lock=True)
    if worker.status != "VERIFIED":
        raise Conflict("not_verified")
    if not agreed:
        raise AppError("face_agree")
    if not photo:
        raise AppError("photo_needed")
    vector = reader.read(clean_jpeg(photo, MAX_SIDE))
    others = repository.area_vectors(session, MODEL, worker.area_id, worker.id)
    if not two_people and (best := _alike(vector, others)) and best[0][0] >= LOOKS_ALIKE:
        raise Conflict("face_taken")
    found = repository.profile(session, worker.id, lock=True)
    if found is None:
        found = FaceProfile(worker_id=worker.id)
        session.add(found)
    found.area_id, found.vector, found.model = worker.area_id, vector.tobytes(), MODEL
    found.notice, found.created_by, found.created_at = FACE_NOTICE, actor.user_id, now
    audit.record(
        session, "face_added", "worker", worker.id, area_id=worker.area_id,
        changes={"notice": FACE_NOTICE, "looks_like_another": two_people},
    )  # fmt: skip
    session.commit()


def _forget(session: Session, worker_ids: Collection[int]) -> None:
    for worker_id, area_id in repository.delete_profiles(session, worker_ids):
        audit.record(session, "face_deleted", "worker", worker_id, area_id=area_id)


def forget_face(session: Session, actor: Actor, worker_id: int) -> None:
    worker = workers.get(session, actor, worker_id)
    _forget(session, [worker.id])
    session.commit()


def forget_own_face(session: Session, actor: Actor) -> None:
    """At once and without a reason. They are then marked by hand like before."""
    if actor.worker_id is not None:
        _forget(session, [actor.worker_id])
        session.commit()


def clean_up(session: Session, now: datetime) -> None:
    """Delete the faces of people who no longer work for us, and old refusals."""
    repository.delete_refusals_before(session, now - REFUSED_KEPT)
    old = repository.older_profiles(session, now - FACE_KEPT)
    working = allocation.with_job_since(session, old, ist_date(now - FACE_KEPT))
    _forget(session, set(old) - working)
    session.commit()
