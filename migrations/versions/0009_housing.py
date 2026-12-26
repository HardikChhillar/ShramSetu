"""housing"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

IMPORTS = "'worker', 'industry', 'owner', 'assignment', 'bank', 'terms'"


def change_imports(kinds: str) -> None:
    op.drop_constraint(op.f("ck_import_batch_kind"), "import_batch", type_="check")
    op.create_check_constraint(op.f("ck_import_batch_kind"), "import_batch", f"kind IN ({kinds})")


def upgrade() -> None:
    op.create_table(
        "property",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("address", sa.String(length=300), nullable=False),
        sa.Column("guests", sa.String(length=8), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("status_reason", sa.String(length=300), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("checked_by", sa.Integer(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'VERIFIED') <= (checked_by IS NOT NULL)", name=op.f("ck_property_checked")
        ),
        sa.CheckConstraint("guests IN ('ANY', 'MEN', 'WOMEN')", name=op.f("ck_property_guests")),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'WAITING', 'VERIFIED', 'REFUSED')", name=op.f("ck_property_status")
        ),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_property_area_id")),
        sa.ForeignKeyConstraint(
            ["checked_by"], ["user_account.id"], name=op.f("fk_property_checked_by")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["user_account.id"], name=op.f("fk_property_owner_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_property")),
    )
    op.create_index("ix_property_area_status", "property", ["area_id", "status"], unique=False)
    op.create_index(
        "uq_property_owner_name",
        "property",
        ["owner_id", sa.literal_column("lower(name)")],
        unique=True,
    )
    op.create_table(
        "property_photo",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("property_id", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=200), nullable=False),
        sa.ForeignKeyConstraint(
            ["property_id"], ["property.id"], name=op.f("fk_property_photo_property_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_property_photo")),
    )
    op.create_index(
        op.f("ix_property_photo_property_id"), "property_photo", ["property_id"], unique=False
    )
    op.create_table(
        "room",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("property_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("rent", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("deposit", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("checked", sa.Boolean(), nullable=False),
        sa.CheckConstraint("deposit >= 0", name=op.f("ck_room_deposit")),
        sa.CheckConstraint("rent > 0", name=op.f("ck_room_rent")),
        sa.ForeignKeyConstraint(["property_id"], ["property.id"], name=op.f("fk_room_property_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_room")),
    )
    op.create_index(
        "uq_room_property_name",
        "room",
        ["property_id", sa.literal_column("lower(name)")],
        unique=True,
    )
    op.create_table(
        "bed",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("closed", sa.Boolean(), nullable=False),
        sa.CheckConstraint("number > 0", name=op.f("ck_bed_number")),
        sa.ForeignKeyConstraint(["room_id"], ["room.id"], name=op.f("fk_bed_room_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bed")),
        sa.UniqueConstraint("room_id", "number", name=op.f("uq_bed_room_id_number")),
    )
    op.create_table(
        "stay",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("property_id", sa.Integer(), nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("bed_id", sa.Integer(), nullable=True),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("rent", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("deposit", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("reason", sa.String(length=300), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_by", sa.Integer(), nullable=True),
        postgresql.ExcludeConstraint(
            (sa.column("bed_id"), "="),
            (sa.text("daterange(start_date, end_date)"), "&&"),
            where=sa.text("status IN ('CONFIRMED', 'STAYING', 'ENDED')"),
            using="gist",
            name="one_guest",
        ),
        postgresql.ExcludeConstraint(
            (sa.column("worker_id"), "="),
            (sa.text("daterange(start_date, end_date)"), "&&"),
            where=sa.text("status IN ('CONFIRMED', 'STAYING', 'ENDED')"),
            using="gist",
            name="one_bed",
        ),
        sa.CheckConstraint("status <> 'ENDED' OR end_date IS NOT NULL", name=op.f("ck_stay_ended")),
        sa.CheckConstraint(
            "status IN ('REQUESTED', 'CONFIRMED', 'STAYING', 'ENDED', 'REFUSED', 'CANCELLED')",
            name=op.f("ck_stay_status"),
        ),
        sa.CheckConstraint(
            "status NOT IN ('CONFIRMED', 'STAYING', 'ENDED') OR bed_id IS NOT NULL",
            name=op.f("ck_stay_bed"),
        ),
        sa.CheckConstraint("end_date >= start_date", name=op.f("ck_stay_period")),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_stay_area_id")),
        sa.ForeignKeyConstraint(["bed_id"], ["bed.id"], name=op.f("fk_stay_bed_id")),
        sa.ForeignKeyConstraint(
            ["confirmed_by"], ["user_account.id"], name=op.f("fk_stay_confirmed_by")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["user_account.id"], name=op.f("fk_stay_created_by")
        ),
        sa.ForeignKeyConstraint(["property_id"], ["property.id"], name=op.f("fk_stay_property_id")),
        sa.ForeignKeyConstraint(["room_id"], ["room.id"], name=op.f("fk_stay_room_id")),
        sa.ForeignKeyConstraint(["worker_id"], ["worker.id"], name=op.f("fk_stay_worker_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stay")),
    )
    op.create_index("ix_stay_area_status", "stay", ["area_id", "status"], unique=False)
    op.create_index("ix_stay_property_status", "stay", ["property_id", "status"], unique=False)
    op.create_index("ix_stay_room_id", "stay", ["room_id"], unique=False)
    op.create_index("ix_stay_worker_id", "stay", ["worker_id"], unique=False)
    op.create_index(
        "uq_stay_bed_now",
        "stay",
        ["bed_id"],
        unique=True,
        postgresql_where=sa.text("status='STAYING'"),
    )
    op.create_index(
        "uq_stay_request",
        "stay",
        ["worker_id"],
        unique=True,
        postgresql_where=sa.text("status='REQUESTED'"),
    )
    op.create_index(
        "uq_stay_worker_now",
        "stay",
        ["worker_id"],
        unique=True,
        postgresql_where=sa.text("status='STAYING'"),
    )
    op.add_column("ticket", sa.Column("stay_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_ticket_stay_id"), "ticket", ["stay_id"], unique=False)
    op.create_foreign_key(op.f("fk_ticket_stay_id"), "ticket", "stay", ["stay_id"], ["id"])
    change_imports(f"{IMPORTS}, 'room'")


def downgrade() -> None:
    # Fails, on purpose, while imports of rooms are on record.
    change_imports(IMPORTS)
    op.drop_constraint(op.f("fk_ticket_stay_id"), "ticket", type_="foreignkey")
    op.drop_index(op.f("ix_ticket_stay_id"), table_name="ticket")
    op.drop_column("ticket", "stay_id")
    op.drop_index(
        "uq_stay_worker_now", table_name="stay", postgresql_where=sa.text("status='STAYING'")
    )
    op.drop_index(
        "uq_stay_request", table_name="stay", postgresql_where=sa.text("status='REQUESTED'")
    )
    op.drop_index(
        "uq_stay_bed_now", table_name="stay", postgresql_where=sa.text("status='STAYING'")
    )
    op.drop_index("ix_stay_worker_id", table_name="stay")
    op.drop_index("ix_stay_room_id", table_name="stay")
    op.drop_index("ix_stay_property_status", table_name="stay")
    op.drop_index("ix_stay_area_status", table_name="stay")
    op.drop_table("stay")
    op.drop_table("bed")
    op.drop_index("uq_room_property_name", table_name="room")
    op.drop_table("room")
    op.drop_index(op.f("ix_property_photo_property_id"), table_name="property_photo")
    op.drop_table("property_photo")
    op.drop_index("uq_property_owner_name", table_name="property")
    op.drop_index("ix_property_area_status", table_name="property")
    op.drop_table("property")
