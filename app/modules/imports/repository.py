from collections.abc import Sequence

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.modules.imports.checks import Checked
from app.modules.imports.models import ImportBatch, ImportRow


def lock(session: Session, batch_id: int) -> ImportBatch | None:
    return session.get(ImportBatch, batch_id, with_for_update=True, populate_existing=True)


def latest(session: Session, limit: int) -> Sequence[ImportBatch]:
    return session.scalars(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(limit)).all()


def add_rows(session: Session, batch_id: int, rows: Sequence[Checked]) -> None:
    session.execute(
        insert(ImportRow),
        [
            {
                "batch_id": batch_id,
                "number": row.number,
                "status": row.status,
                "problems": sorted(set(row.errors + row.warnings)),
                "data": row.data,
            }
            for row in rows
        ],
    )


def delete_rows(session: Session, batch_id: int) -> None:
    session.execute(delete(ImportRow).where(ImportRow.batch_id == batch_id))


def counts(session: Session, batch_id: int) -> dict[str, int]:
    rows = session.execute(
        select(ImportRow.status, func.count())
        .where(ImportRow.batch_id == batch_id)
        .group_by(ImportRow.status)
    )
    return {status: count for status, count in rows}


def next_rows(
    session: Session, batch_id: int, statuses: Sequence[str], limit: int
) -> Sequence[ImportRow]:
    return session.scalars(
        select(ImportRow)
        .where(ImportRow.batch_id == batch_id, ImportRow.status.in_(statuses))
        .order_by(ImportRow.number)
        .limit(limit)
    ).all()


def problem_rows(session: Session, batch_id: int, limit: int | None) -> Sequence[ImportRow]:
    return session.scalars(
        select(ImportRow)
        .where(ImportRow.batch_id == batch_id, ImportRow.status.in_(("ERROR", "WARNING")))
        .order_by(ImportRow.number)
        .limit(limit)
    ).all()
