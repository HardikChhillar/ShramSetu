"""Bulk import: upload -> check (dry run) -> confirm -> import in chunks.

Nothing is created before an admin confirms. Every chunk is its own transaction that also marks its
rows as imported, so a run that stops half-way continues from there and never repeats a row.
"""

import secrets
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from itertools import batched

from sqlalchemy.orm import Session

from app.core.clock import ist_date
from app.core.errors import AppError, Conflict, NotFound, TooLarge
from app.core.i18n import translate
from app.core.permissions import Actor
from app.core.table import safe, to_csv
from app.integrations.storage import Storage
from app.modules.allocation import service as allocation
from app.modules.allocation.compliance import WageRules
from app.modules.allocation.service import ImportedAssignment
from app.modules.auth import accounts
from app.modules.auth.accounts import NewAccount
from app.modules.billing import service as billing
from app.modules.housing import listing as housing
from app.modules.housing.listing import ImportedRoom
from app.modules.imports import repository
from app.modules.imports.checks import Checker
from app.modules.imports.models import KINDS, ImportBatch, ImportRow
from app.modules.imports.reading import COLUMNS, MAX_FILE, BadFile, is_table, read
from app.modules.industries import service as industries
from app.modules.industries.service import NewIndustry
from app.modules.payroll import bank
from app.modules.workers import service as workers
from app.modules.workers.rules import WorkerDetails
from app.modules.workers.service import ImportedWorker

CHUNK = 500


def upload(
    session: Session,
    actor: Actor,
    kind: str,
    filename: str,
    content: bytes,
    storage: Storage,
    now: datetime,
) -> int:
    actor.require("admin")
    name = filename.replace("\\", "/").rsplit("/", 1)[-1][-200:]
    suffix = name.lower().rsplit(".", 1)[-1]
    if kind not in KINDS:
        raise AppError("request_failed")
    if not content:
        raise AppError("file_needed")
    if len(content) > MAX_FILE:
        raise TooLarge("file_too_big")
    if not is_table(name, content):
        raise AppError("file_type")
    key = f"imports/{secrets.token_hex(16)}.{suffix}"
    storage.save(key, content)
    batch = ImportBatch(
        kind=kind, filename=name, storage_key=key, created_by=actor.user_id, created_at=now
    )
    session.add(batch)
    session.commit()
    return batch.id


def check(session: Session, batch_id: int, storage: Storage, now: datetime) -> None:
    """Job: the dry run. One transaction, so a crash leaves the batch ready to be checked again."""
    batch = repository.lock(session, batch_id)
    if batch is None or batch.status != "UPLOADED" or batch.storage_key is None:
        return
    session.info["actor_user_id"] = batch.created_by
    key = batch.storage_key
    try:
        checker = Checker(session, batch.kind, ist_date(now))
        for rows in batched(read(batch.kind, batch.filename, storage.read(key)), 2000):
            repository.add_rows(session, batch.id, checker.check(rows))
        batch.status = "CHECKED"
    except BadFile as exc:
        repository.delete_rows(session, batch.id)
        batch.status, batch.error, batch.error_detail = "FAILED", exc.code, exc.detail[:300]
    batch.storage_key = None
    session.commit()
    storage.delete(key)  # the original may hold columns we must not keep


def _get(session: Session, actor: Actor, batch_id: int, lock: bool = False) -> ImportBatch:
    actor.require("admin")
    batch = repository.lock(session, batch_id) if lock else session.get(ImportBatch, batch_id)
    if batch is None:
        raise NotFound("import_not_found")
    return batch


def confirm(
    session: Session, actor: Actor, batch_id: int, include_warnings: bool, already_checked: bool
) -> None:
    batch = _get(session, actor, batch_id, lock=True)
    if batch.status != "CHECKED":
        raise Conflict("import_moved_on")
    batch.include_warnings, batch.already_checked = include_warnings, already_checked
    batch.confirmed_by, batch.status = actor.user_id, "IMPORTING"
    session.commit()


def _assignment(data: dict[str, str]) -> ImportedAssignment:
    return ImportedAssignment(
        worker_id=int(data["worker_id"]),
        industry_id=int(data["industry_id"]),
        area_id=int(data["area_id"]),
        skill=data["skill"],
        wage_class=data["wage_class"],
        monthly=Decimal(data["monthly_wage"]),
        start_date=date.fromisoformat(data["start_date"]),
    )


def _recheck_assignments(
    session: Session, rows: Sequence[ImportRow], today: date
) -> list[ImportRow]:
    items = {row.number: _assignment(row.data) for row in rows}
    taken = allocation.busy_from(session, {i.worker_id: i.start_date for i in items.values()})
    wage_rules = WageRules(session)
    good = []
    for row in rows:
        item = items[row.number]
        problem = allocation.import_problem(wage_rules, item, today)
        if item.worker_id in taken:
            problem = "worker_taken"
        if problem:
            row.status, row.problems = "ERROR", [problem]
        else:
            good.append(row)
    return good


def _recheck_rooms(session: Session, rows: Sequence[ImportRow]) -> list[ImportRow]:
    keys = {
        row.number: (
            int(row.data["owner_id"]),
            housing.imported_room(row.data)[0]["name"].lower(),
            housing.imported_room(row.data)[1].name.lower(),
        )
        for row in rows
    }
    known = housing.known_rooms(session, list(keys.values()))
    for row in rows:
        if keys[row.number] in known:
            row.status, row.problems = "ERROR", ["room_exists"]
    return [row for row in rows if keys[row.number] not in known]


def _recheck(
    session: Session, batch: ImportBatch, rows: Sequence[ImportRow], today: date
) -> list[ImportRow]:
    """Drop rows whose phone, code, name or worker was taken after the dry run."""
    if batch.kind in ("bank", "terms"):
        return list(rows)
    if batch.kind == "assignment":
        return _recheck_assignments(session, rows, today)
    if batch.kind == "room":
        return _recheck_rooms(session, rows)
    column = "hr_phone" if batch.kind == "industry" else "phone"
    phones = accounts.phones_in_use(session, {r.data[column] for r in rows if r.data.get(column)})
    codes = {r.data["code"] for r in rows if r.data.get("code")}
    names: set[tuple[int, str]] = set()
    if batch.kind == "industry":
        codes, names = industries.taken(session, codes, {r.data["name"].lower() for r in rows})
    elif batch.kind == "worker":
        codes = workers.codes_in_use(session, codes)
    good = []
    for row in rows:
        problems = []
        if row.data.get(column) in phones:
            problems.append("phone_registered")
        if row.data.get("code") in codes:
            problems.append("code_used")
        if names and (int(row.data["area_id"]), row.data["name"].lower()) in names:
            problems.append("industry_exists")
        if problems:
            row.status, row.problems = "ERROR", problems
        else:
            good.append(row)
    return good


def _create(
    session: Session, batch: ImportBatch, data: Sequence[dict[str, str]], now: datetime
) -> list[int]:
    if batch.kind == "worker":
        people = [
            ImportedWorker(
                details=WorkerDetails(
                    d["full_name"],
                    date.fromisoformat(d["date_of_birth"]),
                    d["skill"],
                    d["home_state"],
                ),
                area_id=int(d["area_id"]),
                code=d.get("code") or None,
                phone=d.get("phone") or None,
                aadhaar_last4=d.get("aadhaar_last4") or None,
            )
            for d in data
        ]
        checked_by = batch.confirmed_by if batch.already_checked else None
        return workers.add_imported(session, people, checked_by, now)
    if batch.kind == "owner":
        return accounts.add_imported(
            session,
            [
                NewAccount(d["phone"], d["full_name"], "owner", area_id=int(d["area_id"]))
                for d in data
            ],
        )
    if batch.kind == "bank":
        accounts_found = bank.import_items(data)
        bank.add_many(session, accounts_found, batch.confirmed_by or batch.created_by, now)
        return [item.worker_id for item in accounts_found]
    if batch.kind == "room":
        return housing.add_imported(
            session,
            [
                ImportedRoom(int(d["owner_id"]), int(d["area_id"]), *housing.imported_room(d))
                for d in data
            ],
        )
    if batch.kind == "terms":
        return billing.add_imported(
            session,
            [
                {
                    "industry_id": int(d["industry_id"]),
                    "area_id": int(d["area_id"]),
                    "legal_name": d["legal_name"],
                    "address": d["address"],
                    "gstin": d["gstin"],
                    "margin_percent": Decimal(d["margin_percent"]),
                    "worker_fee": Decimal(d["worker_fee"]),
                }
                for d in data
            ],
        )
    if batch.kind == "assignment":
        items = [_assignment(d) for d in data]
        return allocation.add_imported(session, items, batch.confirmed_by, now)
    ids = industries.add_imported(
        session, [NewIndustry(d["name"], int(d["area_id"]), d.get("code") or None) for d in data]
    )
    accounts.add_imported(
        session,
        [
            NewAccount(d["hr_phone"], d["hr_name"], "hr", industry_id=industry_id)
            for d, industry_id in zip(data, ids, strict=True)
            if d.get("hr_phone")
        ],
    )
    return ids


def run_chunk(session: Session, batch_id: int, now: datetime) -> bool:
    """Job step: import the next rows. The batch lock makes a second worker wait its turn."""
    batch = repository.lock(session, batch_id)
    if batch is None or batch.status != "IMPORTING":
        session.rollback()
        return False
    session.info["actor_user_id"] = batch.confirmed_by
    statuses = ["VALID", "WARNING"] if batch.include_warnings else ["VALID"]
    rows = repository.next_rows(session, batch.id, statuses, CHUNK)
    if not rows:
        batch.status, batch.finished_at = "DONE", now
        session.commit()
        return False
    good = _recheck(session, batch, rows, ist_date(now))
    if good:
        ids = _create(session, batch, [row.data for row in good], now)
        for row, target_id in zip(good, ids, strict=True):
            row.status, row.target_id, row.data = "IMPORTED", target_id, {}
    session.commit()
    return True


def delete(session: Session, actor: Actor, batch_id: int, storage: Storage) -> None:
    """Remove the uploaded rows. People and industries already imported stay."""
    batch = _get(session, actor, batch_id, lock=True)
    if batch.status == "IMPORTING":
        raise Conflict("import_moved_on")
    key = batch.storage_key
    repository.delete_rows(session, batch.id)
    batch.status, batch.storage_key = "DELETED", None
    session.commit()
    if key:
        storage.delete(key)


def latest(session: Session, actor: Actor) -> Sequence[ImportBatch]:
    actor.require("admin")
    return repository.latest(session, 50)


def overview(
    session: Session, actor: Actor, batch_id: int
) -> tuple[ImportBatch, dict[str, int], Sequence[ImportRow]]:
    """The batch, its row counts by status, and the first rows with problems."""
    batch = _get(session, actor, batch_id)
    return (
        batch,
        repository.counts(session, batch_id),
        repository.problem_rows(session, batch_id, 50),
    )


def report(session: Session, actor: Actor, batch_id: int, language: str) -> bytes:
    """Every row with a problem, as a CSV to correct and upload again."""
    batch = _get(session, actor, batch_id)
    columns = list(COLUMNS[batch.kind])
    lines = [["row", "problem", *columns]]
    for row in repository.problem_rows(session, batch_id, None):
        problem = " ".join(translate(language, f"error.{code}") for code in row.problems)
        # Without +91, so that a corrected report can be uploaded as it is.
        values = [safe(str(row.data.get(c, "")).removeprefix("+91")) for c in columns]
        lines.append([str(row.number), problem, *values])
    return to_csv(lines)


EXAMPLES = {
    "worker": ["Example Name", "15/08/1995", "helper", "Bihar", "NEEMRANA", "", "EMP-001", ""],
    "industry": ["Example Works", "NEEMRANA", "", "", ""],
    "owner": ["Example Owner", "9000000000", "NEEMRANA"],
    "bank": ["EMP-001", "Example Name", "000012345678", "ABCD0123456"],
    "terms": [
        "IND-0001",
        "Example Works Pvt Ltd",
        "Plot 1, Neemrana",
        "08AAAAA0000A1Z5",
        "8",
        "30",
    ],
    "room": [
        "9000000000",
        "Example PG",
        "Plot 1, Neemrana",
        "Men",
        "Room 1",
        "4",
        "2500",
        "NEEMRANA",
        "2500",
    ],
    "assignment": ["EMP-001", "IND-0001", "Unskilled", "8000", "01/04/2026"],
}


def template(actor: Actor, kind: str) -> bytes:
    actor.require("admin")
    if kind not in KINDS:
        raise NotFound("page_not_found")
    return to_csv([list(COLUMNS[kind]), EXAMPLES[kind]])
