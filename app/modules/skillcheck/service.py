"""The skill check: a worker answers questions about their trade, an area manager decides.

The idea comes from Shramik.ai; the code and questions are our own. There is no score that follows a
worker around: points are shown to our staff once, the result is only "checked" or "not yet", and
nobody loses a job or money because of it.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit
from app.core.errors import AppError, Conflict, NotFound
from app.core.permissions import Actor
from app.core.redact import remove_long_numbers
from app.modules.skillcheck import questions, repository
from app.modules.skillcheck.models import SkillCheck
from app.modules.skillcheck.questions import OPEN, Choice, choices_for
from app.modules.workers import service as workers
from app.modules.workers.models import Worker

PAGE = 50
AGAIN_AFTER = timedelta(days=7)
LONGEST = 1000


@dataclass(frozen=True)
class OwnCheck:
    skill: str
    last: SkillCheck | None  # for this skill
    choices: Sequence[Choice]  # empty while there is nothing to answer
    again_at: datetime | None


def _open_for(last: SkillCheck | None, now: datetime) -> bool:
    if last is None:
        return True
    return last.status == "NOT_YET" and now >= (last.decided_at or now) + AGAIN_AFTER


def _own(session: Session, actor: Actor) -> tuple[Worker, SkillCheck | None]:
    actor.require("worker")
    worker = workers.own_record(session, actor)
    if worker is None or worker.status != "VERIFIED":
        raise Conflict("skill_verified_first")
    last = repository.latest(session, worker.id)
    # Another trade in the meantime: they may start again, unless answers are still waiting.
    if last is not None and last.skill != worker.skill and last.status != "SENT":
        last = None
    return worker, last


def own(session: Session, actor: Actor, now: datetime) -> OwnCheck:
    worker, last = _own(session, actor)
    ready = _open_for(last, now)
    again = None
    if last is not None and last.status == "NOT_YET" and last.decided_at is not None and not ready:
        again = last.decided_at + AGAIN_AFTER
    return OwnCheck(worker.skill, last, choices_for(worker.skill) if ready else (), again)


def send(session: Session, actor: Actor, given: Mapping[str, str], now: datetime) -> None:
    worker, last = _own(session, actor)
    if last is not None and last.status == "SENT":
        return  # a double tap
    if not _open_for(last, now):
        raise Conflict("skill_later")
    answers, points = {}, 0
    choices = choices_for(worker.skill)
    for question in choices:
        value = given.get(question.key, "")
        if value not in {str(n) for n in range(len(question.options))}:
            raise AppError("skill_answer_all")
        answers[question.key] = value
        points += int(value) == question.right
    for item in OPEN:
        text = remove_long_numbers(given.get(item.key, "").strip())
        if not text:
            raise AppError("skill_answer_all")
        answers[item.key] = text[:LONGEST]
    check = SkillCheck(
        area_id=worker.area_id,
        worker_id=worker.id,
        skill=worker.skill,
        questions=questions.VERSION,
        answers=answers,
        points=points,
        out_of=len(choices),
        sent_at=now,
    )
    session.add(check)
    try:
        session.flush()
        audit.record(session, "sent", "skill_check", check.id, area_id=check.area_id)
        session.commit()
    except IntegrityError:
        session.rollback()  # the same moment twice: already there


@dataclass(frozen=True)
class Waiting:
    check: SkillCheck
    worker: Worker


def waiting(session: Session, actor: Actor, page: int) -> tuple[list[Waiting], bool]:
    actor.require("area_manager", "admin")
    found = repository.waiting(session, actor, (page - 1) * PAGE, PAGE + 1)
    people = workers.get_many(session, {check.worker_id for check in found})
    return [Waiting(c, people[c.worker_id]) for c in found[:PAGE]], len(found) > PAGE


def count_waiting(session: Session, actor: Actor) -> int:
    return repository.count_waiting(session, actor)


def get(session: Session, actor: Actor, check_id: int) -> Waiting:
    actor.require("area_manager", "admin")
    check = repository.get(session, actor, check_id)
    if check is None:
        raise NotFound("page_not_found")
    return Waiting(check, workers.get_many(session, [check.worker_id])[check.worker_id])


def decide(
    session: Session, actor: Actor, check_id: int, passed: bool, note: str, now: datetime
) -> None:
    actor.require("area_manager", "admin")
    check = repository.get(session, actor, check_id, lock=True)
    if check is None:
        raise NotFound("page_not_found")
    if check.status != "SENT":
        raise Conflict("already_decided")
    note = remove_long_numbers(" ".join(note.split()))[:300]
    if not passed and not note:
        raise AppError("reason_needed")
    check.status, check.note = "PASSED" if passed else "NOT_YET", note or None
    check.decided_by, check.decided_at = actor.user_id, now
    changes = {"status": ["SENT", check.status]}
    audit.record(
        session, "decided", "skill_check", check.id, area_id=check.area_id, changes=changes
    )
    session.commit()


def checked(session: Session, people: Collection[Worker]) -> set[int]:
    """Those of these workers whose present skill has been checked. The caller has scoped them."""
    found = repository.passed(session, [w.id for w in people])
    return {w.id for w in people if (w.id, w.skill) in found}
