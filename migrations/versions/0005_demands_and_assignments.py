"""demands and assignments"""

from datetime import date

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

CLASSES = ("UNSKILLED", "SEMI_SKILLED", "SKILLED", "HIGHLY_SKILLED")
# From research-notes-updated.md, mostly secondary sources. Loaded UNVERIFIED: an admin has to
# compare each figure with the official notification before the live system uses it.
WAGES = [
    (
        "Rajasthan",
        date(2023, 1, 1),
        "https://calcguru.in/minimum-wages-rajasthan/",
        ("7410", "7722", "8034", "9334"),
    ),
    (
        "Haryana",
        date(2026, 4, 1),
        "https://www.sgcms.com/regulatory-updates/minimum-rate-of-wages-haryana-april-2026/",
        ("15220.71", "16780.74", "18500.81", "19425.85"),
    ),
]
# The start dates of the ESIC and MIGRANT limits are not in the notes; both applied before 2026.
LIMITS = [
    (
        "EPF",
        "25000",
        date(2026, 9, 17),
        "https://www.lawrbit.com/article/epfo-wage-ceiling-revision-15000-to-25000-hr-compliance-payroll/",
    ),
    (
        "ESIC",
        "21000",
        date(2026, 1, 1),
        "https://www.sgcms.com/regulatory-updates/esic-wage-ceiling-and-exempted-employee-re-notified-under-the-social-security-code/",
    ),
    (
        "MIGRANT",
        "18000",
        date(2026, 1, 1),
        "https://taxguru.in/corporate-law/osh-rules-2026-journey-allowance-audio-visual-worker-compliance-framework.html",
    ),
]


def upgrade() -> None:
    op.create_table(
        "licence",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=60), nullable=False),
        sa.Column("number", sa.String(length=80), nullable=False),
        sa.Column("worker_limit", sa.Integer(), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date(), nullable=False),
        sa.Column("retired", sa.Boolean(), nullable=False),
        sa.CheckConstraint("valid_to >= valid_from", name=op.f("ck_licence_period")),
        sa.CheckConstraint("worker_limit > 0", name=op.f("ck_licence_worker_limit")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_licence")),
        sa.UniqueConstraint("state", "number", name=op.f("uq_licence_state_number")),
    )
    op.create_table(
        "demand",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("industry_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("status_reason", sa.String(length=300), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("core_activity", sa.Boolean(), nullable=False),
        sa.Column("core_reason", sa.String(length=12), nullable=True),
        sa.Column("core_note", sa.Text(), nullable=False),
        sa.Column("replaces_assignment_id", sa.Integer(), nullable=True),
        sa.Column("client_key", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_by", sa.Integer(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "NOT core_activity OR (core_reason IS NOT NULL AND core_note <> '')",
            name=op.f("ck_demand_core_documented"),
        ),
        sa.CheckConstraint(
            "core_reason <> 'SURGE' OR end_date IS NOT NULL", name=op.f("ck_demand_surge_ends")
        ),
        sa.CheckConstraint(
            "core_reason IN ('CUSTOMARY', 'PART_TIME', 'SURGE')", name=op.f("ck_demand_core_reason")
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'SUBMITTED', 'ACCEPTED', 'PARTLY_FILLED', 'FILLED', 'CLOSED', 'CANCELLED')",
            name=op.f("ck_demand_status"),
        ),
        sa.CheckConstraint("end_date >= start_date", name=op.f("ck_demand_period")),
        sa.ForeignKeyConstraint(
            ["accepted_by"], ["user_account.id"], name=op.f("fk_demand_accepted_by")
        ),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_demand_area_id")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["user_account.id"], name=op.f("fk_demand_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_demand_industry_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demand")),
        sa.UniqueConstraint(
            "created_by", "client_key", name=op.f("uq_demand_created_by_client_key")
        ),
    )
    op.create_index("ix_demand_area_status", "demand", ["area_id", "status"], unique=False)
    op.create_index(op.f("ix_demand_industry_id"), "demand", ["industry_id"], unique=False)
    op.create_index(
        "uq_demand_one_replacement",
        "demand",
        ["replaces_assignment_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'CANCELLED'"),
    )
    op.create_table(
        "minimum_wage",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=60), nullable=False),
        sa.Column("wage_class", sa.String(length=16), nullable=False),
        sa.Column("monthly", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=False),
        sa.Column("verified_by", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "wage_class IN ('UNSKILLED', 'SEMI_SKILLED', 'SKILLED', 'HIGHLY_SKILLED')",
            name=op.f("ck_minimum_wage_wage_class"),
        ),
        sa.CheckConstraint(
            "(verified_by IS NULL) = (verified_at IS NULL)", name=op.f("ck_minimum_wage_verified")
        ),
        sa.CheckConstraint("monthly > 0", name=op.f("ck_minimum_wage_monthly")),
        sa.ForeignKeyConstraint(
            ["verified_by"], ["user_account.id"], name=op.f("fk_minimum_wage_verified_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_minimum_wage")),
        sa.UniqueConstraint(
            "state",
            "wage_class",
            "effective_from",
            name=op.f("uq_minimum_wage_state_wage_class_effective_from"),
        ),
    )
    op.create_table(
        "statutory_limit",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("monthly", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=False),
        sa.Column("verified_by", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('EPF', 'ESIC', 'MIGRANT')", name=op.f("ck_statutory_limit_kind")
        ),
        sa.CheckConstraint(
            "(verified_by IS NULL) = (verified_at IS NULL)",
            name=op.f("ck_statutory_limit_verified"),
        ),
        sa.CheckConstraint("monthly > 0", name=op.f("ck_statutory_limit_monthly")),
        sa.ForeignKeyConstraint(
            ["verified_by"], ["user_account.id"], name=op.f("fk_statutory_limit_verified_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_statutory_limit")),
        sa.UniqueConstraint(
            "kind", "effective_from", name=op.f("uq_statutory_limit_kind_effective_from")
        ),
    )
    op.create_table(
        "demand_line",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("demand_id", sa.Integer(), nullable=False),
        sa.Column("skill", sa.String(length=40), nullable=False),
        sa.Column("wage_class", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("monthly_wage", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("filled", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "wage_class IN ('UNSKILLED', 'SEMI_SKILLED', 'SKILLED', 'HIGHLY_SKILLED')",
            name=op.f("ck_demand_line_wage_class"),
        ),
        sa.CheckConstraint("filled BETWEEN 0 AND quantity", name=op.f("ck_demand_line_filled")),
        sa.CheckConstraint("monthly_wage > 0", name=op.f("ck_demand_line_monthly_wage")),
        sa.CheckConstraint("quantity BETWEEN 1 AND 2000", name=op.f("ck_demand_line_quantity")),
        sa.ForeignKeyConstraint(
            ["demand_id"], ["demand.id"], name=op.f("fk_demand_line_demand_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demand_line")),
    )
    op.create_index(op.f("ix_demand_line_demand_id"), "demand_line", ["demand_id"], unique=False)
    op.create_table(
        "assignment",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("industry_id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("demand_line_id", sa.Integer(), nullable=True),
        sa.Column("skill", sa.String(length=40), nullable=False),
        sa.Column("wage_class", sa.String(length=16), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("end_reason", sa.String(length=16), nullable=True),
        sa.Column("cancelled", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        postgresql.ExcludeConstraint(
            (sa.column("worker_id"), "="),
            (sa.text("daterange(start_date, end_date, '[]')"), "&&"),
            where=sa.text("NOT cancelled"),
            using="gist",
            name="one_job",
        ),
        sa.CheckConstraint(
            "end_reason IN ('LEFT', 'INDUSTRY_ASKED', 'WORK_FINISHED', 'MISTAKE', 'OTHER', 'REPLACED')",
            name=op.f("ck_assignment_end_reason"),
        ),
        sa.CheckConstraint(
            "wage_class IN ('UNSKILLED', 'SEMI_SKILLED', 'SKILLED', 'HIGHLY_SKILLED')",
            name=op.f("ck_assignment_wage_class"),
        ),
        sa.CheckConstraint("end_date >= start_date", name=op.f("ck_assignment_period")),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_assignment_area_id")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["user_account.id"], name=op.f("fk_assignment_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["demand_line_id"], ["demand_line.id"], name=op.f("fk_assignment_demand_line_id")
        ),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_assignment_industry_id")
        ),
        sa.ForeignKeyConstraint(["worker_id"], ["worker.id"], name=op.f("fk_assignment_worker_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assignment")),
    )
    op.create_index(
        "ix_assignment_area_industry", "assignment", ["area_id", "industry_id"], unique=False
    )
    op.create_index(
        op.f("ix_assignment_demand_line_id"), "assignment", ["demand_line_id"], unique=False
    )
    op.create_index(op.f("ix_assignment_industry_id"), "assignment", ["industry_id"], unique=False)
    op.create_index(op.f("ix_assignment_worker_id"), "assignment", ["worker_id"], unique=False)
    op.create_table(
        "assignment_wage",
        sa.Column("assignment_id", sa.Integer(), nullable=False),
        sa.Column("from_date", sa.Date(), nullable=False),
        sa.Column("monthly", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("minimum_wage_id", sa.Integer(), nullable=False),
        sa.CheckConstraint("monthly > 0", name=op.f("ck_assignment_wage_monthly")),
        sa.ForeignKeyConstraint(
            ["assignment_id"], ["assignment.id"], name=op.f("fk_assignment_wage_assignment_id")
        ),
        sa.ForeignKeyConstraint(
            ["minimum_wage_id"],
            ["minimum_wage.id"],
            name=op.f("fk_assignment_wage_minimum_wage_id"),
        ),
        sa.PrimaryKeyConstraint("assignment_id", "from_date", name=op.f("pk_assignment_wage")),
    )
    op.create_index(
        op.f("ix_assignment_wage_minimum_wage_id"),
        "assignment_wage",
        ["minimum_wage_id"],
        unique=False,
    )
    # The two tables point at each other, so this one is added at the end.
    op.create_foreign_key(
        op.f("fk_demand_replaces_assignment_id"),
        "demand",
        "assignment",
        ["replaces_assignment_id"],
        ["id"],
    )
    op.drop_constraint(op.f("ck_import_batch_kind"), "import_batch", type_="check")
    op.create_check_constraint(
        op.f("ck_import_batch_kind"),
        "import_batch",
        "kind IN ('worker', 'industry', 'owner', 'assignment')",
    )
    wage = sa.table(
        "minimum_wage",
        sa.column("state"),
        sa.column("wage_class"),
        sa.column("monthly"),
        sa.column("effective_from", sa.Date),
        sa.column("source_url"),
    )
    op.bulk_insert(
        wage,
        [
            {
                "state": state,
                "wage_class": wage_class,
                "monthly": monthly,
                "effective_from": effective_from,
                "source_url": source,
            }
            for state, effective_from, source, amounts in WAGES
            for wage_class, monthly in zip(CLASSES, amounts, strict=True)
        ],
    )
    limit = sa.table(
        "statutory_limit",
        sa.column("kind"),
        sa.column("monthly"),
        sa.column("effective_from", sa.Date),
        sa.column("source_url"),
    )
    op.bulk_insert(
        limit,
        [
            {
                "kind": kind,
                "monthly": monthly,
                "effective_from": effective_from,
                "source_url": source,
            }
            for kind, monthly, effective_from, source in LIMITS
        ],
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM import_row WHERE batch_id IN "
        "(SELECT id FROM import_batch WHERE kind = 'assignment')"
    )
    op.execute("DELETE FROM import_batch WHERE kind = 'assignment'")
    op.drop_constraint(op.f("ck_import_batch_kind"), "import_batch", type_="check")
    op.create_check_constraint(
        op.f("ck_import_batch_kind"), "import_batch", "kind IN ('worker', 'industry', 'owner')"
    )
    op.drop_constraint(op.f("fk_demand_replaces_assignment_id"), "demand", type_="foreignkey")
    op.drop_index(op.f("ix_assignment_wage_minimum_wage_id"), table_name="assignment_wage")
    op.drop_table("assignment_wage")
    op.drop_index(op.f("ix_assignment_worker_id"), table_name="assignment")
    op.drop_index(op.f("ix_assignment_industry_id"), table_name="assignment")
    op.drop_index(op.f("ix_assignment_demand_line_id"), table_name="assignment")
    op.drop_index("ix_assignment_area_industry", table_name="assignment")
    op.drop_table("assignment")
    op.drop_index(op.f("ix_demand_line_demand_id"), table_name="demand_line")
    op.drop_table("demand_line")
    op.drop_table("statutory_limit")
    op.drop_table("minimum_wage")
    op.drop_index(
        "uq_demand_one_replacement",
        table_name="demand",
        postgresql_where=sa.text("status <> 'CANCELLED'"),
    )
    op.drop_index(op.f("ix_demand_industry_id"), table_name="demand")
    op.drop_index("ix_demand_area_status", table_name="demand")
    op.drop_table("demand")
    op.drop_table("licence")
