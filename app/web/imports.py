from typing import Annotated

from fastapi import APIRouter, File, Form, Request, Response, UploadFile
from fastapi.responses import HTMLResponse

from app.core.clock import utcnow
from app.core.errors import AppError
from app.core.permissions import Actor
from app.integrations.storage import get_storage
from app.jobs import check_import, run_import
from app.modules.auth import accounts
from app.modules.auth.deps import CurrentActor, Db
from app.modules.imports import service
from app.modules.imports.models import KINDS
from app.modules.imports.reading import MAX_FILE
from app.modules.industries import service as industries
from app.web.account import go
from app.web.render import language, render

router = APIRouter(prefix="/admin", include_in_schema=False)


def download(content: bytes, name: str) -> Response:
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def list_page(
    request: Request, session: Db, actor: Actor, error: AppError | None = None
) -> HTMLResponse:
    batches = service.latest(session, actor)
    return render(
        request,
        "imports.html",
        error.status if error else 200,
        error=error.code if error else "",
        batches=batches,
        kinds=KINDS,
    )


@router.get("/imports")
def imports(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    return list_page(request, session, actor)


@router.post("/imports")
def upload(
    request: Request,
    session: Db,
    actor: CurrentActor,
    kind: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> Response:
    actor.require("admin")
    content = file.file.read(MAX_FILE + 1) if file else b""
    name = (file.filename if file else None) or ""
    try:
        batch_id = service.upload(session, actor, kind, name, content, get_storage(), utcnow())
    except AppError as exc:
        return list_page(request, session, actor, exc)
    check_import.send(batch_id)
    return go(f"/admin/imports/{batch_id}")


@router.get("/imports/template/{kind}.csv")
def template(actor: CurrentActor, kind: str) -> Response:
    return download(service.template(actor, kind), f"{kind}-template.csv")


@router.get("/imports/{batch_id}")
def batch(request: Request, session: Db, actor: CurrentActor, batch_id: int) -> HTMLResponse:
    item, counts, problems = service.overview(session, actor, batch_id)
    return render(request, "import.html", b=item, counts=counts, problems=problems)


@router.get("/imports/{batch_id}/report.csv")
def report(request: Request, session: Db, actor: CurrentActor, batch_id: int) -> Response:
    content = service.report(session, actor, batch_id, language(request))
    return download(content, f"import-{batch_id}-problems.csv")


@router.post("/imports/{batch_id}")
def confirm(
    session: Db,
    actor: CurrentActor,
    batch_id: int,
    include_warnings: Annotated[bool, Form()] = False,
    already_checked: Annotated[bool, Form()] = False,
) -> Response:
    service.confirm(session, actor, batch_id, include_warnings, already_checked)
    run_import.send(batch_id)
    return go(f"/admin/imports/{batch_id}")


@router.post("/imports/{batch_id}/again")
def again(session: Db, actor: CurrentActor, batch_id: int) -> Response:
    """Send the job once more, for example after the job worker was restarted."""
    item, _, _ = service.overview(session, actor, batch_id)
    if item.status == "UPLOADED":
        check_import.send(batch_id)
    elif item.status == "IMPORTING":
        run_import.send(batch_id)
    return go(f"/admin/imports/{batch_id}")


@router.post("/imports/{batch_id}/delete")
def delete(session: Db, actor: CurrentActor, batch_id: int) -> Response:
    service.delete(session, actor, batch_id, get_storage())
    return go("/admin/imports")


@router.get("/industries")
def industry_list(request: Request, session: Db, actor: CurrentActor) -> HTMLResponse:
    found = industries.everything(session, actor)
    return render(request, "industries.html", industries=found, areas=accounts.area_names(session))
