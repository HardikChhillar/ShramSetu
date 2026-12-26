"""enrolment and imports"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

WORKER_CHECKS = {
    "status": "status IN ('PENDING', 'VERIFIED', 'REJECTED')",
    "identity_kind": (
        "identity_kind IN ('AADHAAR', 'VOTER_ID', 'DRIVING_LICENCE', 'PAN', 'PASSPORT')"
    ),
    "aadhaar_last4": "aadhaar_last4 ~ '^[0-9]{4}$'",
    "has_birth_date": "is_sample OR date_of_birth IS NOT NULL",
    "adult": "date_of_birth <= enrolled_on - interval '18 years'",
}


def upgrade() -> None:
    op.execute("CREATE SEQUENCE worker_code_seq")
    op.execute("CREATE SEQUENCE industry_code_seq")
    op.create_table(
        "document",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("storage_key", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('PHOTO')", name=op.f("ck_document_kind")),
        sa.ForeignKeyConstraint(["worker_id"], ["worker.id"], name=op.f("fk_document_worker_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document")),
        sa.UniqueConstraint("worker_id", "kind", name=op.f("uq_document_worker_id_kind")),
    )
    op.create_table(
        "import_batch",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("filename", sa.String(length=200), nullable=False),
        sa.Column("storage_key", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("error", sa.String(length=40), nullable=True),
        sa.Column("error_detail", sa.String(length=300), nullable=True),
        sa.Column("include_warnings", sa.Boolean(), nullable=False),
        sa.Column("already_checked", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_by", sa.Integer(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('worker', 'industry', 'owner')", name=op.f("ck_import_batch_kind")
        ),
        sa.CheckConstraint(
            "status IN ('UPLOADED', 'CHECKED', 'IMPORTING', 'DONE', 'FAILED', 'DELETED')",
            name=op.f("ck_import_batch_status"),
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by"], ["user_account.id"], name=op.f("fk_import_batch_confirmed_by")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["user_account.id"], name=op.f("fk_import_batch_created_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_import_batch")),
    )
    op.create_table(
        "import_row",
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("problems", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('VALID', 'WARNING', 'ERROR', 'IMPORTED')", name=op.f("ck_import_row_status")
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["import_batch.id"], name=op.f("fk_import_row_batch_id")
        ),
        sa.PrimaryKeyConstraint("batch_id", "number", name=op.f("pk_import_row")),
    )
    op.create_index(
        "ix_import_row_status", "import_row", ["batch_id", "status", "number"], unique=False
    )
    op.add_column("consent", sa.Column("assisted_by", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_consent_assisted_by"), "consent", "user_account", ["assisted_by"], ["id"]
    )
    op.create_index(
        "uq_industry_area_name",
        "industry",
        ["area_id", sa.literal_column("lower(name)")],
        unique=True,
    )
    op.add_column(
        "otp_challenge",
        sa.Column("purpose", sa.String(length=8), nullable=False, server_default="LOGIN"),
    )
    op.add_column("otp_challenge", sa.Column("created_by", sa.Integer(), nullable=True))
    op.add_column("otp_challenge", sa.Column("worker_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_otp_challenge_created_by"), "otp_challenge", "user_account", ["created_by"], ["id"]
    )
    op.create_foreign_key(
        op.f("fk_otp_challenge_worker_id"), "otp_challenge", "worker", ["worker_id"], ["id"]
    )
    op.add_column("user_account", sa.Column("enrolled_by", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_user_account_enrolled_by"), "user_account", "user_account", ["enrolled_by"], ["id"]
    )
    op.add_column("worker", sa.Column("date_of_birth", sa.Date(), nullable=True))
    op.add_column(
        "worker",
        sa.Column("enrolled_on", sa.Date(), nullable=False, server_default=sa.func.current_date()),
    )
    op.add_column(
        "worker",
        sa.Column("status", sa.String(length=10), nullable=False, server_default="VERIFIED"),
    )
    op.add_column("worker", sa.Column("status_reason", sa.String(length=300), nullable=True))
    op.add_column("worker", sa.Column("checked_by", sa.Integer(), nullable=True))
    op.add_column("worker", sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("worker", sa.Column("identity_kind", sa.String(length=20), nullable=True))
    op.add_column("worker", sa.Column("aadhaar_last4", sa.String(length=4), nullable=True))
    op.drop_index(op.f("ix_worker_area_id"), table_name="worker")
    op.create_index("ix_worker_area_status", "worker", ["area_id", "status"], unique=False)
    op.create_index(
        "ix_worker_same_person",
        "worker",
        ["date_of_birth", sa.literal_column("lower(full_name)")],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_worker_checked_by"),
        "worker",
        "user_account",
        ["checked_by"],
        ["id"],
        use_alter=True,
    )
    # The defaults were only for rows that existed before; the application always gives a value.
    op.alter_column("otp_challenge", "purpose", server_default=None)
    op.alter_column("worker", "enrolled_on", server_default=None)
    op.alter_column("worker", "status", server_default=None)
    op.create_check_constraint(
        op.f("ck_otp_challenge_purpose"), "otp_challenge", "purpose IN ('LOGIN', 'ENROL')"
    )
    for name, rule in WORKER_CHECKS.items():
        op.create_check_constraint(op.f(f"ck_worker_{name}"), "worker", rule)


def downgrade() -> None:
    op.execute("DROP SEQUENCE worker_code_seq")
    op.execute("DROP SEQUENCE industry_code_seq")
    for name in WORKER_CHECKS:
        op.drop_constraint(op.f(f"ck_worker_{name}"), "worker", type_="check")
    op.drop_constraint(op.f("fk_worker_checked_by"), "worker", type_="foreignkey")
    op.drop_index("ix_worker_same_person", table_name="worker")
    op.drop_index("ix_worker_area_status", table_name="worker")
    op.create_index(op.f("ix_worker_area_id"), "worker", ["area_id"], unique=False)
    op.drop_column("worker", "aadhaar_last4")
    op.drop_column("worker", "identity_kind")
    op.drop_column("worker", "checked_at")
    op.drop_column("worker", "checked_by")
    op.drop_column("worker", "status_reason")
    op.drop_column("worker", "status")
    op.drop_column("worker", "enrolled_on")
    op.drop_column("worker", "date_of_birth")
    op.drop_constraint(op.f("fk_user_account_enrolled_by"), "user_account", type_="foreignkey")
    op.drop_column("user_account", "enrolled_by")
    op.drop_constraint(op.f("fk_otp_challenge_worker_id"), "otp_challenge", type_="foreignkey")
    op.drop_constraint(op.f("fk_otp_challenge_created_by"), "otp_challenge", type_="foreignkey")
    op.drop_column("otp_challenge", "worker_id")
    op.drop_column("otp_challenge", "created_by")
    op.drop_column("otp_challenge", "purpose")
    op.drop_index("uq_industry_area_name", table_name="industry")
    op.drop_constraint(op.f("fk_consent_assisted_by"), "consent", type_="foreignkey")
    op.drop_column("consent", "assisted_by")
    op.drop_index("ix_import_row_status", table_name="import_row")
    op.drop_table("import_row")
    op.drop_table("import_batch")
    op.drop_table("document")
