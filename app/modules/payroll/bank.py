"""Workers' bank details: one person enters them, another compares them with the passbook."""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, aliased

from app.core.errors import AppError, NotFound
from app.core.i18n import translate
from app.core.permissions import Actor
from app.integrations.sms import SmsSender
from app.modules.auth import accounts
from app.modules.payroll.models import BankAccount
from app.modules.workers import service as workers
from app.modules.workers.rules import clean_name

PAGE = 50


@dataclass(frozen=True)
class NewAccount:
    worker_id: int
    area_id: int
    holder_name: str
    account_number: str
    ifsc: str


def parse(holder_name: str, account_number: str, ifsc: str) -> tuple[str, str, str]:
    """Tidy what was typed, or raise with the first problem."""
    name = clean_name(holder_name)
    number = re.sub(r"[\s-]", "", account_number)
    code = re.sub(r"\s", "", ifsc).upper()
    if name is None:
        raise AppError("name_invalid")
    if not re.fullmatch(r"[0-9]{9,18}", number):
        raise AppError("account_invalid")
    if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", code):
        raise AppError("ifsc_invalid")
    return name, number, code


def add_many(session: Session, items: Sequence[NewAccount], added_by: int, now: datetime) -> None:
    """New details wait for a check; the old ones are used until then. The caller commits."""
    session.execute(
        update(BankAccount)
        .where(
            BankAccount.worker_id.in_([item.worker_id for item in items]),
            BankAccount.status == "WAITING",
        )
        .values(status="REFUSED")
    )
    session.add_all(
        BankAccount(
            worker_id=item.worker_id,
            area_id=item.area_id,
            holder_name=item.holder_name,
            account_number=item.account_number,
            ifsc=item.ifsc,
            status="WAITING",
            added_by=added_by,
            added_at=now,
        )
        for item in items
    )
    session.flush()


def add(
    session: Session,
    actor: Actor,
    worker_id: int,
    holder_name: str,
    account_number: str,
    account_again: str,
    ifsc: str,
    now: datetime,
) -> None:
    worker = workers.get(session, actor, worker_id, lock=True)
    name, number, code = parse(holder_name, account_number, ifsc)
    if number != re.sub(r"[\s-]", "", account_again):
        raise AppError("account_differs")
    item = NewAccount(worker.id, worker.area_id, name, number, code)
    add_many(session, [item], actor.user_id, now)
    session.commit()


def of_worker(session: Session, actor: Actor, worker_id: int) -> list[BankAccount]:
    """The account in use and the one that waits for a check, if any."""
    workers.get(session, actor, worker_id)
    found = checked(session, [worker_id])
    waiting = session.scalars(
        select(BankAccount).where(
            BankAccount.worker_id == worker_id, BankAccount.status == "WAITING"
        )
    )
    return [*found.values(), *waiting]


def checked(session: Session, worker_ids: Collection[int]) -> dict[int, BankAccount]:
    rows = session.scalars(
        select(BankAccount)
        .distinct(BankAccount.worker_id)
        .where(BankAccount.worker_id.in_(worker_ids), BankAccount.status == "CHECKED")
        .order_by(BankAccount.worker_id, BankAccount.id.desc())
    )
    return {row.worker_id: row for row in rows}


def waiting(
    session: Session, actor: Actor, page: int
) -> tuple[Sequence[BankAccount], set[int], bool]:
    """Details to check, and which of them have an account number another worker also uses."""
    actor.require("payroll", "admin")
    found = session.scalars(
        select(BankAccount)
        .where(BankAccount.status == "WAITING")
        .order_by(BankAccount.id)
        .offset((page - 1) * PAGE)
        .limit(PAGE + 1)
    ).all()
    other = aliased(BankAccount)
    shared = session.scalars(
        select(BankAccount.id)
        .join(other, other.account_number == BankAccount.account_number)
        .where(
            BankAccount.id.in_([row.id for row in found]),
            other.worker_id != BankAccount.worker_id,
            other.status != "REFUSED",
        )
    )
    return found[:PAGE], set(shared), len(found) > PAGE


def count_waiting(session: Session, actor: Actor) -> int:
    if actor.role not in ("payroll", "admin"):
        return 0
    query = select(func.count(BankAccount.id)).where(BankAccount.status == "WAITING")
    return session.scalar(query) or 0


def decide(
    session: Session, actor: Actor, ids: Collection[int], correct: bool, now: datetime
) -> list[int]:
    """Returns the workers whose earlier account was replaced, to tell them."""
    actor.require("payroll", "admin")
    if not ids:
        raise AppError("sheets_needed")
    rows = session.scalars(
        select(BankAccount)
        .where(BankAccount.id.in_(ids))
        .order_by(BankAccount.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if len(rows) != len(set(ids)):
        raise NotFound("page_not_found")
    todo = [row for row in rows if row.status == "WAITING"]  # a repeated tap changes nothing
    if correct and any(row.added_by == actor.user_id for row in todo):
        raise AppError("own_bank")
    before = checked(session, [row.worker_id for row in todo])
    for row in todo:
        row.status = "CHECKED" if correct else "REFUSED"
        row.checked_by, row.checked_at = actor.user_id, now
    session.commit()
    return sorted(before) if correct else []


def notify(session: Session, worker_id: int, sms: SmsSender) -> None:
    """Warns the worker, in case someone else changed the account."""
    message = " ".join(translate(lang, "sms.BANK_CHANGED") for lang in ("hi", "en"))
    for phone in accounts.worker_phones(session, [worker_id]).values():
        sms.send(phone, message)


def import_items(data: Sequence[Mapping[str, str]]) -> list[NewAccount]:
    return [
        NewAccount(
            int(d["worker_id"]),
            int(d["area_id"]),
            d["holder_name"],
            d["account_number"],
            d["ifsc"],
        )
        for d in data
    ]
