from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

KINDS = ("worker", "industry", "owner", "assignment", "bank", "terms", "room")
STATUSES = ("UPLOADED", "CHECKED", "IMPORTING", "DONE", "FAILED", "DELETED")
ROW_STATUSES = ("VALID", "WARNING", "ERROR", "IMPORTED")


class ImportBatch(Base):
    __tablename__ = "import_batch"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"kind IN {KINDS}", name="kind"),
        CheckConstraint(f"status IN {STATUSES}", name="status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    filename: Mapped[str] = mapped_column(String(200))
    storage_key: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="UPLOADED")
    error: Mapped[str | None] = mapped_column(String(40))
    error_detail: Mapped[str | None] = mapped_column(String(300))
    include_warnings: Mapped[bool] = mapped_column(default=False)
    already_checked: Mapped[bool] = mapped_column(default=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ImportRow(Base):
    """One spreadsheet row. `data` is emptied once the row has been imported."""

    __tablename__ = "import_row"
    __table_args__ = (
        CheckConstraint(f"status IN {ROW_STATUSES}", name="status"),
        Index("ix_import_row_status", "batch_id", "status", "number"),
    )
    batch_id: Mapped[int] = mapped_column(ForeignKey("import_batch.id"), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(String(8))
    problems: Mapped[list[str]] = mapped_column(JSONB)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    target_id: Mapped[int | None]
