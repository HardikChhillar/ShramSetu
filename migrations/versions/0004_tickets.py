"""tickets"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# Hours to resolve. Admins change them on the deadlines page.
DEADLINES = {
    "WAGES": 48, "ATTENDANCE": 72, "WORKPLACE": 72, "SAFETY": 4, "HARASSMENT": 4, "OTHER": 72,
    "ROOM": 24, "WATER": 24,
}  # fmt: skip


def upgrade() -> None:
    op.create_table(
        "ticket_deadline",
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("hours", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "category IN ('WAGES', 'ATTENDANCE', 'WORKPLACE', 'SAFETY', 'HARASSMENT', 'OTHER', 'ROOM', 'WATER')",
            name=op.f("ck_ticket_deadline_category"),
        ),
        sa.CheckConstraint("hours BETWEEN 1 AND 720", name=op.f("ck_ticket_deadline_hours")),
        sa.PrimaryKeyConstraint("category", name=op.f("pk_ticket_deadline")),
    )
    op.create_table(
        "ticket",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("industry_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("client_key", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("photo_key", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("private", sa.Boolean(), nullable=False),
        sa.Column("about_user_id", sa.Integer(), nullable=True),
        sa.Column("shared", sa.Boolean(), nullable=False),
        sa.Column("assigned_to", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopened", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "(status = 'OPEN') = (assigned_to IS NULL)", name=op.f("ck_ticket_assigned_unless_open")
        ),
        sa.CheckConstraint(
            "category IN ('WAGES', 'ATTENDANCE', 'WORKPLACE', 'SAFETY', 'HARASSMENT', 'OTHER', 'ROOM', 'WATER')",
            name=op.f("ck_ticket_category"),
        ),
        sa.CheckConstraint("kind IN ('WORK', 'STAY')", name=op.f("ck_ticket_kind")),
        sa.CheckConstraint(
            "private OR category NOT IN ('SAFETY', 'HARASSMENT')", name=op.f("ck_ticket_is_private")
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED')",
            name=op.f("ck_ticket_status"),
        ),
        sa.CheckConstraint(
            "NOT (private AND shared)", name=op.f("ck_ticket_private_is_not_shared")
        ),
        sa.ForeignKeyConstraint(
            ["about_user_id"], ["user_account.id"], name=op.f("fk_ticket_about_user_id")
        ),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_ticket_area_id")),
        sa.ForeignKeyConstraint(
            ["assigned_to"], ["user_account.id"], name=op.f("fk_ticket_assigned_to")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["user_account.id"], name=op.f("fk_ticket_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_ticket_industry_id")
        ),
        sa.ForeignKeyConstraint(["worker_id"], ["worker.id"], name=op.f("fk_ticket_worker_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ticket")),
        sa.UniqueConstraint(
            "created_by", "client_key", name=op.f("uq_ticket_created_by_client_key")
        ),
    )
    op.create_index(
        "ix_ticket_area_status_due", "ticket", ["area_id", "status", "due_at"], unique=False
    )
    op.create_index(op.f("ix_ticket_assigned_to"), "ticket", ["assigned_to"], unique=False)
    op.create_index(op.f("ix_ticket_industry_id"), "ticket", ["industry_id"], unique=False)
    op.create_index(
        "ix_ticket_unfinished_due",
        "ticket",
        ["due_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('OPEN', 'ASSIGNED', 'IN_PROGRESS')"),
    )
    op.create_index(op.f("ix_ticket_worker_id"), "ticket", ["worker_id"], unique=False)
    op.create_table(
        "ticket_event",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=12), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("for_worker", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('CREATED', 'ASSIGNED', 'STARTED', 'RESOLVED', 'CLOSED', 'REOPENED', 'COMMENT', 'ESCALATED', 'SHARED', 'UNSHARED', 'PRIVATE', 'ABOUT')",
            name=op.f("ck_ticket_event_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["user_account.id"], name=op.f("fk_ticket_event_actor_user_id")
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"], ["ticket.id"], name=op.f("fk_ticket_event_ticket_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ticket_event")),
    )
    op.create_index(op.f("ix_ticket_event_ticket_id"), "ticket_event", ["ticket_id"], unique=False)
    op.bulk_insert(
        sa.table("ticket_deadline", sa.column("category"), sa.column("hours")),
        [{"category": category, "hours": hours} for category, hours in DEADLINES.items()],
    )
    op.execute(
        """
        CREATE FUNCTION ticket_event_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'ticket_event is append-only';
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER ticket_event_append_only BEFORE UPDATE OR DELETE ON ticket_event "
        "FOR EACH ROW EXECUTE FUNCTION ticket_event_is_append_only()"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_ticket_event_ticket_id"), table_name="ticket_event")
    op.drop_table("ticket_event")
    op.drop_index(op.f("ix_ticket_worker_id"), table_name="ticket")
    op.drop_index(
        "ix_ticket_unfinished_due",
        table_name="ticket",
        postgresql_where=sa.text("status IN ('OPEN', 'ASSIGNED', 'IN_PROGRESS')"),
    )
    op.drop_index(op.f("ix_ticket_industry_id"), table_name="ticket")
    op.drop_index(op.f("ix_ticket_assigned_to"), table_name="ticket")
    op.drop_index("ix_ticket_area_status_due", table_name="ticket")
    op.drop_table("ticket")
    op.drop_table("ticket_deadline")
    op.execute("DROP FUNCTION ticket_event_is_append_only()")
