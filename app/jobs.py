"""Background jobs. Run with `dramatiq app.jobs`.

Job arguments are logged and kept in Redis: pass ids, never personal data or codes.
"""

import dramatiq
from dramatiq.brokers.redis import RedisBroker
from dramatiq.brokers.stub import StubBroker

from app import models  # noqa: F401  (registers every table)
from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.db import session_factory
from app.integrations.sms import get_sms
from app.integrations.storage import get_storage
from app.modules.allocation import service as allocation
from app.modules.attendance import register
from app.modules.auth import service as auth
from app.modules.gate import service as gate
from app.modules.housing import service as housing
from app.modules.imports import service as imports
from app.modules.insurance import service as insurance
from app.modules.payroll import bank
from app.modules.payroll import service as payroll
from app.modules.tickets import service as tickets

settings = get_settings()
if settings.app_env == "test":
    dramatiq.set_broker(StubBroker())
else:
    dramatiq.set_broker(RedisBroker(url=settings.redis_url))  # type: ignore[no-untyped-call]


@dramatiq.actor(max_retries=3, min_backoff=1000, max_age=120_000)
def send_otp(challenge_id: int) -> None:
    with session_factory()() as session:
        auth.send_otp(session, challenge_id, get_sms(), utcnow())


# Both import jobs can safely run twice: finished work is skipped.
@dramatiq.actor(max_retries=5, time_limit=1_800_000)
def check_import(batch_id: int) -> None:
    with session_factory()() as session:
        imports.check(session, batch_id, get_storage(), utcnow())


@dramatiq.actor(max_retries=5, time_limit=1_800_000)
def run_import(batch_id: int) -> None:
    more = True
    while more:
        with session_factory()() as session:
            more = imports.run_chunk(session, batch_id, utcnow())


@dramatiq.actor(max_retries=3, max_age=3_600_000)
def notify_ticket(ticket_id: int, about: str) -> None:
    with session_factory()() as session:
        tickets.notify(session, ticket_id, about, get_sms())


@dramatiq.actor(max_retries=3, max_age=3_600_000)
def notify_assignment(assignment_id: int) -> None:
    with session_factory()() as session:
        allocation.notify(session, assignment_id, get_sms())


@dramatiq.actor(max_retries=3, max_age=3_600_000)
def notify_day(worker_id: int) -> None:
    with session_factory()() as session:
        register.notify(session, worker_id, get_sms())


@dramatiq.actor(max_retries=3, time_limit=600_000)
def calculate_run(run_id: int) -> None:
    with session_factory()() as session:
        payroll.calculate_job(session, run_id, utcnow())


@dramatiq.actor(max_retries=3, max_age=3_600_000)
def notify_bank(worker_id: int) -> None:
    with session_factory()() as session:
        bank.notify(session, worker_id, get_sms())


@dramatiq.actor(max_retries=3, max_age=3_600_000)
def notify_room_worker(stay_id: int) -> None:
    with session_factory()() as session:
        housing.notify_worker(session, stay_id, get_sms())


@dramatiq.actor(max_retries=3, max_age=3_600_000)
def notify_room_owner(property_id: int) -> None:
    with session_factory()() as session:
        housing.notify_owner(session, property_id, get_sms())


@dramatiq.actor(max_retries=0, max_age=50_000)
def ticket_deadlines() -> None:
    with session_factory()() as session:
        for ticket_id in tickets.escalate_overdue(session, utcnow()):
            notify_ticket.send(ticket_id, "OVERDUE")
        tickets.close_old(session, utcnow())


@dramatiq.actor(max_retries=3, max_age=3_600_000)
def notify_insurance(user_id: int, days: int, count: int) -> None:
    with session_factory()() as session:
        insurance.notify(session, user_id, days, count, get_sms())


@dramatiq.actor(max_retries=0, max_age=1_800_000)
def clean_up() -> None:
    with session_factory()() as session:
        auth.clean_up(session, utcnow())
        gate.clean_up(session, utcnow())


@dramatiq.actor(max_retries=0, max_age=1_800_000)
def insurance_alerts() -> None:
    with session_factory()() as session:
        for user_id, days, count in insurance.due_alerts(session, utcnow()):
            notify_insurance.send(user_id, days, count)


# max_age: after an outage, drop stale ticks. One fresh tick catches everything up.
@dramatiq.actor(max_retries=0, max_age=10_000)
def sample_tick() -> None:
    from app.sample.live import tick

    if get_settings().sample_data_enabled:
        with session_factory()() as session:
            tick(session, utcnow())
