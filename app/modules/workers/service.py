import secrets
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import Select, Subquery
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, NotFound
from app.core.files import clean_jpeg, signed_url
from app.core.permissions import Actor
from app.integrations.storage import Storage
from app.modules.auth import accounts
from app.modules.workers import repository, rules
from app.modules.workers.models import IDENTITY_KINDS, STATUSES, Document, Worker
from app.modules.workers.rules import WorkerDetails
from app.modules.workers.schemas import Decision

PAGE = 50


# --- for other services


def get_many(session: Session, ids: Collection[int]) -> dict[int, Worker]:
    """For other services, with ids they have already checked against the actor."""
    return {worker.id: worker for worker in repository.by_ids(session, ids)}


def directory() -> Subquery:
    """Id, code, full_name and home_state of all workers, for other services to join with records
    they have already limited to what the actor may see."""
    return repository.directory()


def available(
    session: Session,
    actor: Actor,
    area_id: int,
    skill: str,
    text: str,
    busy: Select[tuple[int]],
    limit: int,
) -> Sequence[Worker]:
    """Verified workers of an area who are not in `busy`, those with the skill first."""
    actor.require("admin", "area_manager")
    return repository.available(session, actor, area_id, skill, text, busy, limit)


def by_codes(session: Session, codes: Collection[str]) -> dict[str, Worker]:
    """For the import, which only admins run."""
    return {worker.code: worker for worker in repository.by_codes(session, codes)}


@dataclass(frozen=True)
class ImportedWorker:
    details: WorkerDetails
    area_id: int
    code: str | None
    phone: str | None
    aadhaar_last4: str | None


def codes_in_use(session: Session, codes: Collection[str]) -> set[str]:
    return repository.codes_in_use(session, codes)


def existing_people(
    session: Session, people: Collection[tuple[date, str]]
) -> set[tuple[date, str]]:
    return set(repository.same_person(session, people))


def add_imported(
    session: Session, people: Sequence[ImportedWorker], checked_by: int | None, now: datetime
) -> list[int]:
    """Create workers and, where there is a phone, their accounts. The caller commits."""
    codes = iter(repository.new_codes(session, sum(p.code is None for p in people)))
    workers = [
        Worker(
            area_id=p.area_id,
            code=p.code or next(codes),
            full_name=p.details.full_name,
            date_of_birth=p.details.date_of_birth,
            skill=p.details.skill,
            home_state=p.details.home_state,
            enrolled_on=ist_date(now),
            status="VERIFIED" if checked_by else "PENDING",
            checked_by=checked_by,
            checked_at=now if checked_by else None,
            aadhaar_last4=p.aadhaar_last4,
        )
        for p in people
    ]
    session.add_all(workers)
    session.flush()
    accounts.add_imported(
        session,
        [
            accounts.NewAccount(p.phone, p.details.full_name, "worker", worker_id=worker.id)
            for p, worker in zip(people, workers, strict=True)
            if p.phone
        ],
    )
    return [worker.id for worker in workers]


# --- reading


def own_record(session: Session, actor: Actor) -> Worker | None:
    return get_many(session, [actor.worker_id]).get(actor.worker_id) if actor.worker_id else None


def search(
    session: Session, actor: Actor, text: str = "", status: str = "", page: int = 1
) -> tuple[Sequence[Worker], bool]:
    """One page of workers, and whether there are more."""
    actor.require("admin", "area_manager")
    status = status if status in STATUSES else ""
    offset = (page - 1) * PAGE
    found = repository.search(session, actor, text.strip(), status, offset, PAGE + 1)
    return found[:PAGE], len(found) > PAGE


def count_verified(session: Session, actor: Actor) -> dict[int, int]:
    """By area."""
    return repository.count_verified(session, actor)


def count_pending(session: Session, actor: Actor) -> int:
    return repository.count_pending(session, actor)


def get(session: Session, actor: Actor, worker_id: int, lock: bool = False) -> Worker:
    actor.require("admin", "area_manager")
    worker = repository.get(session, actor, worker_id, lock)
    if worker is None:
        raise NotFound("worker_not_found")
    return worker


def possible_duplicates(session: Session, actor: Actor, worker: Worker) -> list[Worker]:
    """Others with the same name and birth date, limited to what this person may open."""
    if worker.date_of_birth is None:
        return []
    key = (worker.date_of_birth, worker.full_name.lower())
    ids = repository.same_person(session, [key]).get(key, [])
    found = (repository.get(session, actor, i) for i in ids if i != worker.id)
    return [other for other in found if other is not None]


def photo_url(session: Session, actor: Actor, worker: Worker, now: datetime) -> str | None:
    """Call with a worker returned by `get` or `own_record`, which check access."""
    document = repository.photo(session, worker.id)
    return signed_url(actor, document.storage_key, now) if document else None


# --- changing


def _details(values: Mapping[str, str], now: datetime) -> WorkerDetails:
    details, problems = rules.check(values, ist_date(now))
    if details is None:
        raise AppError(problems[0])
    return details


def _check_area(session: Session, actor: Actor, area_id: int | None) -> int:
    allowed = set(accounts.area_names(session))
    if actor.role == "area_manager":
        allowed &= actor.area_ids
    if area_id not in allowed or area_id is None:
        raise AppError("area_choose")
    return area_id


def _apply(worker: Worker, details: WorkerDetails, area_id: int) -> None:
    worker.full_name, worker.date_of_birth = details.full_name, details.date_of_birth
    worker.skill, worker.home_state = details.skill, details.home_state
    worker.area_id = area_id


def _set_photo(
    session: Session, worker: Worker, content: bytes, storage: Storage, now: datetime
) -> str | None:
    """Store a cleaned photo; returns the replaced file's key, to delete after commit."""
    content = clean_jpeg(content)
    key = f"workers/{worker.id}/{secrets.token_hex(16)}.jpg"
    storage.save(key, content)
    document = repository.photo(session, worker.id)
    old = document.storage_key if document else None
    if document is None:
        document = Document(worker_id=worker.id, kind="PHOTO")
        session.add(document)
    document.storage_key, document.created_at = key, now
    return old


def enrol(
    session: Session,
    actor: Actor,
    user_id: int,
    values: Mapping[str, str],
    area_id: int | None,
    photo: bytes | None,
    storage: Storage,
    now: datetime,
) -> Worker:
    """Create the worker record for an account whose phone and consent are confirmed."""
    user = accounts.unenrolled_user(session, actor, user_id)
    details = _details(values, now)
    area_id = _check_area(session, actor, area_id)
    if not photo:
        raise AppError("photo_needed")
    [code] = repository.new_codes(session, 1)
    worker = Worker(code=code, enrolled_on=ist_date(now))
    _apply(worker, details, area_id)
    session.add(worker)
    session.flush()
    _set_photo(session, worker, photo, storage, now)
    user.worker_id, user.full_name = worker.id, worker.full_name
    session.commit()
    return worker


def update(
    session: Session,
    actor: Actor,
    worker_id: int,
    values: Mapping[str, str],
    area_id: int | None,
    photo: bytes | None,
    storage: Storage,
    now: datetime,
) -> None:
    """Staff correct a record in their area. Workers correct their own until it is verified."""
    if actor.role == "worker":
        own = actor.worker_id == worker_id
        worker = session.get(Worker, worker_id, with_for_update=True) if own else None
        if worker is None:
            raise NotFound("worker_not_found")
        if worker.status == "VERIFIED":
            raise Conflict("already_verified")
        worker.status, worker.status_reason = "PENDING", None
    else:
        worker = get(session, actor, worker_id, lock=True)
    _apply(worker, _details(values, now), _check_area(session, actor, area_id))
    old = _set_photo(session, worker, photo, storage, now) if photo else None
    accounts.rename(session, worker.id, worker.full_name)
    session.commit()
    if old:
        storage.delete(old)


def decide(
    session: Session, actor: Actor, worker_id: int, decision: Decision, now: datetime
) -> None:
    """Verify after seeing an identity document, or send back with a reason."""
    worker = get(session, actor, worker_id, lock=True)
    if worker.status != "PENDING":
        raise Conflict("already_decided")
    if decision.approve:
        last4 = decision.aadhaar_last4.strip()
        if decision.identity_kind not in IDENTITY_KINDS:
            raise AppError("identity_needed")
        if decision.identity_kind == "AADHAAR":
            if not (len(last4) == 4 and last4.isascii() and last4.isdigit()):
                raise AppError("last4_needed")
            worker.aadhaar_last4 = last4
        worker.identity_kind = decision.identity_kind
        worker.status, worker.status_reason = "VERIFIED", None
    else:
        reason = " ".join(decision.reason.split())
        if not reason:
            raise AppError("reason_needed")
        worker.status, worker.status_reason = "REJECTED", reason[:300]
    worker.checked_by, worker.checked_at = actor.user_id, now
    session.commit()


def confirm_phone(
    session: Session, actor: Actor, token: str, code: str, agreed: bool, now: datetime
) -> tuple[int, int | None]:
    """Finish the staff OTP step: the account id, and the worker it belongs to if there is one."""
    user, worker_id = accounts.confirm_assisted(session, actor, token, code, agreed, now)
    if worker_id is not None:
        worker = get(session, actor, worker_id, lock=True)
        if accounts.worker_phones(session, [worker.id]):
            raise Conflict("has_phone")
        user.worker_id, user.full_name = worker.id, worker.full_name
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise Conflict("phone_taken") from exc
    return user.id, worker_id
