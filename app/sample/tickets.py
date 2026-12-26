"""A few sample tickets in different states. Added once."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Actor
from app.integrations.storage import get_storage
from app.modules.auth.models import User
from app.modules.tickets import service
from app.modules.tickets.models import Ticket
from app.modules.tickets.schemas import TicketInput
from app.modules.workers import service as workers

# Hours ago, raised by the demo worker or else for someone by the manager, kind, category, text.
TICKETS = [
    (70, True, "WORK", "WAGES", "पिछले महीने के वेतन में दो दिन कम गिने गए हैं।"),
    (60, False, "STAY", "WATER", "सुबह 6 बजे से पानी नहीं आ रहा है।"),
    (20, False, "WORK", "WORKPLACE", "कैंटीन में पीने का पानी साफ़ नहीं है।"),
    (9, True, "STAY", "ROOM", "कमरे की छत से पानी टपक रहा है।"),
    (3, False, "WORK", "ATTENDANCE", "कल की हाज़िरी नहीं दिख रही है।"),
    (1, True, "WORK", "SAFETY", "मशीन का सुरक्षा कवर टूटा हुआ है।"),
]


def seed_tickets(session: Session, now: datetime) -> None:
    if session.scalar(select(Ticket.id).limit(1)) is not None:
        return
    users = {u.role: u for u in session.scalars(select(User).where(User.is_sample))}
    worker, manager = users["worker"], users["area_manager"]
    area = workers.get_many(session, [worker.worker_id or 0])[worker.worker_id or 0].area_id
    me = Actor(worker.id, worker.full_name, "worker", worker_id=worker.worker_id)
    staff = Actor(manager.id, manager.full_name, "area_manager", frozenset([area]))
    for n, (hours, own, kind, category, text) in enumerate(TICKETS, start=1):
        then = now - timedelta(hours=hours)
        data = TicketInput(
            kind=kind, category=category, details=text, client_key=f"sample-ticket-{n:04}"
        )
        # Someone near the demo worker, so that the industry HR login has something to see.
        other = None if own else (worker.worker_id or 0) + 12 * n
        ticket, _ = service.create(
            session, me if own else staff, data, None, get_storage(), then, other
        )
        if category in ("ATTENDANCE", "WORKPLACE", "WAGES"):
            later = then + timedelta(hours=1)
            service.assign(session, staff, ticket.id, None, later)
            service.start(session, staff, ticket.id, later)
            if category == "WORKPLACE":
                service.share(session, staff, ticket.id, True, later)
            if category == "ATTENDANCE":
                service.resolve(session, staff, ticket.id, "हाज़िरी ठीक कर दी गई है।", later)
