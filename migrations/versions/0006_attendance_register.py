"""attendance register"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "attendance_dispute",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("industry_id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("work_date", sa.Date(), nullable=False),
        sa.Column("claim", sa.String(length=10), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("reply", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'OPEN') = (decided_by IS NULL)", name=op.f("ck_attendance_dispute_decided")
        ),
        sa.CheckConstraint(
            "claim IN ('PRESENT', 'HALF_DAY', 'ABSENT', 'PAID_LEAVE', 'OVERTIME')",
            name=op.f("ck_attendance_dispute_claim"),
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'ACCEPTED', 'REFUSED')", name=op.f("ck_attendance_dispute_status")
        ),
        sa.ForeignKeyConstraint(
            ["area_id"], ["area.id"], name=op.f("fk_attendance_dispute_area_id")
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["user_account.id"], name=op.f("fk_attendance_dispute_decided_by")
        ),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_attendance_dispute_industry_id")
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"], ["worker.id"], name=op.f("fk_attendance_dispute_worker_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_dispute")),
        sa.UniqueConstraint(
            "worker_id", "work_date", name=op.f("uq_attendance_dispute_worker_id_work_date")
        ),
    )
    op.create_index(
        "ix_attendance_dispute_area_status",
        "attendance_dispute",
        ["area_id", "status"],
        unique=False,
    )
    op.create_table(
        "attendance_sheet",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("industry_id", sa.Integer(), nullable=False),
        sa.Column("shift_id", sa.Integer(), nullable=False),
        sa.Column("work_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("submitted_by", sa.Integer(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by", sa.Integer(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'APPROVED') = (approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name=op.f("ck_attendance_sheet_approved"),
        ),
        sa.CheckConstraint(
            "status IN ('SUBMITTED', 'SENT_BACK', 'APPROVED')",
            name=op.f("ck_attendance_sheet_status"),
        ),
        sa.CheckConstraint(
            "approved_by <> submitted_by", name=op.f("ck_attendance_sheet_two_people")
        ),
        sa.ForeignKeyConstraint(
            ["approved_by"], ["user_account.id"], name=op.f("fk_attendance_sheet_approved_by")
        ),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_attendance_sheet_area_id")),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_attendance_sheet_industry_id")
        ),
        sa.ForeignKeyConstraint(
            ["shift_id"], ["shift.id"], name=op.f("fk_attendance_sheet_shift_id")
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by"], ["user_account.id"], name=op.f("fk_attendance_sheet_submitted_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_sheet")),
        sa.UniqueConstraint(
            "shift_id", "work_date", name=op.f("uq_attendance_sheet_shift_id_work_date")
        ),
    )
    op.create_index(
        "ix_attendance_sheet_industry",
        "attendance_sheet",
        ["industry_id", "work_date"],
        unique=False,
    )
    op.create_index(
        "ix_attendance_sheet_status",
        "attendance_sheet",
        ["status", "area_id", "work_date"],
        unique=False,
    )
    op.create_table(
        "attendance",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("sheet_id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("assignment_id", sa.Integer(), nullable=False),
        sa.Column("work_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("overtime", sa.Numeric(precision=4, scale=2), nullable=False),
        sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "overtime = 0 OR status IN ('PRESENT', 'HALF_DAY')",
            name=op.f("ck_attendance_overtime_worked"),
        ),
        sa.CheckConstraint(
            "status IN ('PRESENT', 'HALF_DAY', 'ABSENT', 'PAID_LEAVE')",
            name=op.f("ck_attendance_status"),
        ),
        sa.CheckConstraint("overtime BETWEEN 0 AND 12", name=op.f("ck_attendance_overtime")),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_attendance_area_id")),
        sa.ForeignKeyConstraint(
            ["assignment_id"], ["assignment.id"], name=op.f("fk_attendance_assignment_id")
        ),
        sa.ForeignKeyConstraint(
            ["sheet_id"], ["attendance_sheet.id"], name=op.f("fk_attendance_sheet_id")
        ),
        sa.ForeignKeyConstraint(["worker_id"], ["worker.id"], name=op.f("fk_attendance_worker_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance")),
        sa.UniqueConstraint(
            "worker_id", "work_date", name=op.f("uq_attendance_worker_id_work_date")
        ),
    )
    op.create_index(
        op.f("ix_attendance_assignment_id"), "attendance", ["assignment_id"], unique=False
    )
    op.create_index(op.f("ix_attendance_sheet_id"), "attendance", ["sheet_id"], unique=False)
    op.create_table(
        "attendance_correction",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("attendance_id", sa.Integer(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("old_status", sa.String(length=10), nullable=True),
        sa.Column("old_overtime", sa.Numeric(precision=4, scale=2), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("overtime", sa.Numeric(precision=4, scale=2), nullable=False),
        sa.CheckConstraint(
            "overtime = 0 OR status IN ('PRESENT', 'HALF_DAY')",
            name=op.f("ck_attendance_correction_overtime_worked"),
        ),
        sa.CheckConstraint("reason <> ''", name=op.f("ck_attendance_correction_reason")),
        sa.CheckConstraint(
            "status IN ('PRESENT', 'HALF_DAY', 'ABSENT', 'PAID_LEAVE')",
            name=op.f("ck_attendance_correction_status"),
        ),
        sa.CheckConstraint(
            "overtime BETWEEN 0 AND 12", name=op.f("ck_attendance_correction_overtime")
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["user_account.id"],
            name=op.f("fk_attendance_correction_actor_user_id"),
        ),
        sa.ForeignKeyConstraint(
            ["attendance_id"],
            ["attendance.id"],
            name=op.f("fk_attendance_correction_attendance_id"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_correction")),
    )
    op.create_index(
        op.f("ix_attendance_correction_attendance_id"),
        "attendance_correction",
        ["attendance_id"],
        unique=False,
    )
    op.execute(
        """
        CREATE FUNCTION attendance_correction_is_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'attendance_correction is append-only';
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER attendance_correction_append_only BEFORE UPDATE OR DELETE "
        "ON attendance_correction FOR EACH ROW "
        "EXECUTE FUNCTION attendance_correction_is_append_only()"
    )
    # An approved day may change only as a correction, which always sets a new corrected_at.
    op.execute(
        """
        CREATE FUNCTION approved_attendance_is_locked() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'INSERT'
                AND (SELECT status FROM attendance_sheet WHERE id = OLD.sheet_id) = 'APPROVED'
                AND (TG_OP = 'DELETE' OR NEW.sheet_id <> OLD.sheet_id
                     OR NEW.corrected_at IS NULL
                     OR NEW.corrected_at IS NOT DISTINCT FROM OLD.corrected_at)
            THEN
                RAISE EXCEPTION 'approved attendance changes only through a correction';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            IF NEW.corrected_at IS NULL
                AND (SELECT status FROM attendance_sheet WHERE id = NEW.sheet_id) = 'APPROVED'
            THEN
                RAISE EXCEPTION 'approved attendance changes only through a correction';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER approved_attendance_locked BEFORE INSERT OR UPDATE OR DELETE "
        "ON attendance "
        "FOR EACH ROW EXECUTE FUNCTION approved_attendance_is_locked()"
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_attendance_correction_attendance_id"), table_name="attendance_correction"
    )
    op.drop_table("attendance_correction")
    op.drop_index(op.f("ix_attendance_sheet_id"), table_name="attendance")
    op.drop_index(op.f("ix_attendance_assignment_id"), table_name="attendance")
    op.drop_table("attendance")
    op.drop_index("ix_attendance_sheet_status", table_name="attendance_sheet")
    op.drop_index("ix_attendance_sheet_industry", table_name="attendance_sheet")
    op.drop_table("attendance_sheet")
    op.drop_index("ix_attendance_dispute_area_status", table_name="attendance_dispute")
    op.drop_table("attendance_dispute")
    op.execute("DROP FUNCTION approved_attendance_is_locked()")
    op.execute("DROP FUNCTION attendance_correction_is_append_only()")
