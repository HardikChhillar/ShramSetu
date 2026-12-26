"""For gate devices, not for people: they send their own key instead of a login."""

from typing import Annotated

from fastapi import APIRouter, Cookie, File, Form, Header, UploadFile

from app.core.clock import IST, utcnow
from app.core.files import MAX_PHOTO
from app.integrations.faces import get_face_reader
from app.modules.auth.deps import Db
from app.modules.gate import service
from app.modules.gate.schemas import Greeting, MachineBatch, MachineResults

router = APIRouter(prefix="/api/v1/gate", tags=["gate"])
GATE_COOKIE = "gate"


@router.post("/punches")
def machine(
    session: Db, body: MachineBatch, authorization: Annotated[str, Header()] = ""
) -> MachineResults:
    """From the computer beside a fingerprint machine: `Authorization: Bearer KEY`."""
    source = service.device(session, authorization.removeprefix("Bearer "), "FINGERPRINT")
    sent = [(punch.number, punch.at) for punch in body.punches]
    return MachineResults(results=service.from_machine(session, source, sent, utcnow()))


@router.post("/face")
def face(
    session: Db,
    photo: Annotated[UploadFile | None, File()] = None,
    number: Annotated[int | None, Form(ge=1, lt=2**31)] = None,
    gate: Annotated[str, Cookie()] = "",
) -> Greeting:
    source = service.device(session, gate, "FACE")
    content = photo.file.read(MAX_PHOTO + 1) if photo else None
    found = service.from_face(session, source, content, number, get_face_reader(), utcnow())
    return Greeting(name=found.name, kind=found.kind, time=f"{found.at.astimezone(IST):%H:%M}")
