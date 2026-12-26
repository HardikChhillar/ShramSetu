"""Audit trail.

Models that set `__audited__ = True` are recorded automatically on every ORM insert, update and
delete, in the same transaction. Bulk statements (`session.execute(insert(...))`) bypass this, so
code that uses them on real data must call `record` itself.
"""

from collections.abc import Sequence
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, event, insert, inspect, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.orm.unitofwork import UOWTransaction

from app.core.clock import utcnow
from app.core.db import Base

MASKED = {"phone", "account_number"}


class AuditLog(Base):
    """Append-only: a database trigger refuses updates and deletes."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_entity", "entity", "entity_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    entity: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[str] = mapped_column(String(60))
    area_id: Mapped[int | None]
    changes: Mapped[dict[str, Any]] = mapped_column(JSONB)


def _plain(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field in MASKED:
        return f"…{str(value)[-4:]}"
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    return value if isinstance(value, bool | int | str) else str(value)


def _entry(
    session: Session,
    action: str,
    entity: str,
    entity_id: object,
    actor_user_id: int | None,
    area_id: int | None,
    changes: dict[str, Any],
) -> dict[str, Any]:
    return {
        "at": utcnow(),
        "actor_user_id": actor_user_id or session.info.get("actor_user_id"),
        "action": action,
        "entity": entity,
        "entity_id": str(entity_id),
        "area_id": area_id,
        "changes": changes,
    }


def record(
    session: Session,
    action: str,
    entity: str,
    entity_id: object,
    *,
    actor_user_id: int | None = None,
    area_id: int | None = None,
    changes: dict[str, Any] | None = None,
) -> None:
    entry = _entry(session, action, entity, entity_id, actor_user_id, area_id, changes or {})
    session.execute(insert(AuditLog), [entry])


def _changes(item: Any, action: str) -> dict[str, Any]:
    result = {}
    for attribute in inspect(item).mapper.column_attrs:
        field = attribute.key
        history = inspect(item).attrs[field].history
        if action == "update":
            if history.has_changes():
                old = history.deleted[0] if history.deleted else None
                result[field] = [_plain(field, old), _plain(field, getattr(item, field))]
        elif getattr(item, field) is not None:
            result[field] = _plain(field, getattr(item, field))
    return result


@event.listens_for(Session, "after_flush")
def _record_changes(session: Session, _: UOWTransaction) -> None:
    entries = []
    for action, items in (
        ("create", session.new),
        ("update", session.dirty),
        ("delete", session.deleted),
    ):
        for item in list(items):
            if not getattr(item, "__audited__", False):
                continue
            changes = _changes(item, action)
            if changes:
                key = inspect(item).mapper.primary_key_from_instance(item)
                area_id = (
                    item.id if item.__tablename__ == "area" else getattr(item, "area_id", None)
                )
                name = item.__tablename__
                entries.append(
                    _entry(session, action, name, "/".join(map(str, key)), None, area_id, changes)
                )
    if entries:
        session.execute(insert(AuditLog), entries)


def latest(session: Session, before_id: int | None, limit: int) -> Sequence[AuditLog]:
    query = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    return session.scalars(query.where(AuditLog.id < before_id) if before_id else query).all()
