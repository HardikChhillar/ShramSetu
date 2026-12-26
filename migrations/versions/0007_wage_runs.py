"""wage runs"""

from datetime import date

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


MARKS = "'PRESENT', 'HALF_DAY', 'ABSENT', 'PAID_LEAVE'"
MORE_MARKS = "'PRESENT', 'HALF_DAY', 'ABSENT', 'PAID_LEAVE', 'WEEKLY_OFF', 'HOLIDAY'"
IMPORTS = "'worker', 'industry', 'owner', 'assignment'"
EPF = (
    "https://www.nishithdesai.com/research-and-articles/hotline/hr-law-hotline/"
    "raising-the-epfo-bar-central-government-increases-the-wage-ceiling-to-inr-25000-15634"
)
ESIC = "https://esic.gov.in/contribution"
# All UNVERIFIED until an admin compares them with the official notifications. EPF_CHARGES is
# insurance (EDLI) 0.5% and administration 0.5%; the second was not confirmed by any source.
RATES = [
    ("EPF_WORKER", "12.00", "2018-06-01", EPF),
    ("EPF_EMPLOYER", "12.00", "2018-06-01", EPF),
    ("EPF_CHARGES", "1.00", "2018-06-01", EPF),
    ("ESIC_WORKER", "0.75", "2019-07-01", ESIC),
    ("ESIC_EMPLOYER", "3.25", "2019-07-01", ESIC),
]


def change_check(table: str, name: str, rule: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, rule)


def change_marks(marks: str, imports: str) -> None:
    change_check("attendance", "status", f"status IN ({marks})")
    change_check("attendance_correction", "status", f"status IN ({marks})")
    change_check("attendance_dispute", "claim", f"claim IN ({marks}, 'OVERTIME')")
    change_check("import_batch", "kind", f"kind IN ({imports})")


def upgrade() -> None:
    op.create_table(
        "bank_account",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("holder_name", sa.String(length=160), nullable=False),
        sa.Column("account_number", sa.String(length=18), nullable=False),
        sa.Column("ifsc", sa.String(length=11), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("added_by", sa.Integer(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_by", sa.Integer(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'CHECKED') <= (checked_by IS NOT NULL)", name=op.f("ck_bank_account_checked")
        ),
        sa.CheckConstraint(
            "account_number ~ '^[0-9]{9,18}$'", name=op.f("ck_bank_account_account_number")
        ),
        sa.CheckConstraint("ifsc ~ '^[A-Z]{4}0[A-Z0-9]{6}$'", name=op.f("ck_bank_account_ifsc")),
        sa.CheckConstraint(
            "status <> 'CHECKED' OR checked_by <> added_by", name=op.f("ck_bank_account_two_people")
        ),
        sa.CheckConstraint(
            "status IN ('WAITING', 'CHECKED', 'REFUSED')", name=op.f("ck_bank_account_status")
        ),
        sa.ForeignKeyConstraint(
            ["added_by"], ["user_account.id"], name=op.f("fk_bank_account_added_by")
        ),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_bank_account_area_id")),
        sa.ForeignKeyConstraint(
            ["checked_by"], ["user_account.id"], name=op.f("fk_bank_account_checked_by")
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"], ["worker.id"], name=op.f("fk_bank_account_worker_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bank_account")),
    )
    op.create_index("ix_bank_account_number", "bank_account", ["account_number"], unique=False)
    op.create_index("ix_bank_account_worker", "bank_account", ["worker_id", "status"], unique=False)
    op.create_index(
        "uq_bank_account_waiting",
        "bank_account",
        ["worker_id"],
        unique=True,
        postgresql_where=sa.text("status = 'WAITING'"),
    )
    op.create_table(
        "contribution_rate",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=14), nullable=False),
        sa.Column("percent", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=False),
        sa.Column("verified_by", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('EPF_WORKER', 'EPF_EMPLOYER', 'EPF_CHARGES', 'ESIC_WORKER', 'ESIC_EMPLOYER')",
            name=op.f("ck_contribution_rate_kind"),
        ),
        sa.CheckConstraint(
            "(verified_by IS NULL) = (verified_at IS NULL)",
            name=op.f("ck_contribution_rate_verified"),
        ),
        sa.CheckConstraint(
            "percent > 0 AND percent <= 25", name=op.f("ck_contribution_rate_percent")
        ),
        sa.ForeignKeyConstraint(
            ["verified_by"], ["user_account.id"], name=op.f("fk_contribution_rate_verified_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contribution_rate")),
        sa.UniqueConstraint(
            "kind", "effective_from", name=op.f("uq_contribution_rate_kind_effective_from")
        ),
    )
    op.create_table(
        "wage_run",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("industry_id", sa.Integer(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("problems", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("blocked", sa.Boolean(), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("calculated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_by", sa.Integer(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.Integer(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'APPROVED') = (approved_by IS NOT NULL)", name=op.f("ck_wage_run_approved")
        ),
        sa.CheckConstraint(
            "(status = 'DRAFT') = (submitted_by IS NULL)", name=op.f("ck_wage_run_submitted")
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'SUBMITTED', 'APPROVED')", name=op.f("ck_wage_run_status")
        ),
        sa.CheckConstraint("approved_by <> submitted_by", name=op.f("ck_wage_run_two_people")),
        sa.CheckConstraint("extract(day FROM month) = 1", name=op.f("ck_wage_run_month")),
        sa.ForeignKeyConstraint(
            ["approved_by"], ["user_account.id"], name=op.f("fk_wage_run_approved_by")
        ),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_wage_run_area_id")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["user_account.id"], name=op.f("fk_wage_run_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_wage_run_industry_id")
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by"], ["user_account.id"], name=op.f("fk_wage_run_submitted_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_wage_run")),
        sa.UniqueConstraint("industry_id", "month", name=op.f("uq_wage_run_industry_id_month")),
    )
    op.create_index("ix_wage_run_month", "wage_run", ["month", "status"], unique=False)
    op.create_table(
        "payslip",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("monthly", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("present", sa.Integer(), nullable=False),
        sa.Column("half_days", sa.Integer(), nullable=False),
        sa.Column("paid_leave", sa.Integer(), nullable=False),
        sa.Column("holidays", sa.Integer(), nullable=False),
        sa.Column("weekly_offs", sa.Integer(), nullable=False),
        sa.Column("absent", sa.Integer(), nullable=False),
        sa.Column("paid_days", sa.Numeric(precision=4, scale=1), nullable=False),
        sa.Column("overtime_hours", sa.Numeric(precision=5, scale=1), nullable=False),
        sa.Column("basic", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("overtime_pay", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("arrears", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("gross", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("epf", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("esic", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("recovered", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("other", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("net", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("employer_epf", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("employer_esic", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.CheckConstraint(
            "2 * (epf + esic + recovered + other) <= gross", name=op.f("ck_payslip_half")
        ),
        sa.CheckConstraint("gross = basic + overtime_pay + arrears", name=op.f("ck_payslip_gross")),
        sa.CheckConstraint(
            "least(basic, overtime_pay, arrears, epf, esic, recovered, other) >= 0",
            name=op.f("ck_payslip_not_negative"),
        ),
        sa.CheckConstraint(
            "net = gross - epf - esic - recovered - other", name=op.f("ck_payslip_net")
        ),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_payslip_area_id")),
        sa.ForeignKeyConstraint(["run_id"], ["wage_run.id"], name=op.f("fk_payslip_run_id")),
        sa.ForeignKeyConstraint(["worker_id"], ["worker.id"], name=op.f("fk_payslip_worker_id")),
        sa.PrimaryKeyConstraint("run_id", "worker_id", name=op.f("pk_payslip")),
    )
    op.create_index("ix_payslip_worker_id", "payslip", ["worker_id"], unique=False)
    op.create_table(
        "wage_adjustment",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("basic", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("overtime", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["wage_run.id"], name=op.f("fk_wage_adjustment_run_id")
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"], ["worker.id"], name=op.f("fk_wage_adjustment_worker_id")
        ),
        sa.PrimaryKeyConstraint("run_id", "worker_id", "month", name=op.f("pk_wage_adjustment")),
    )
    op.create_table(
        "wage_deduction",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=12), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('ADVANCE', 'INCOME_TAX', 'COURT_ORDER')", name=op.f("ck_wage_deduction_kind")
        ),
        sa.CheckConstraint("note <> ''", name=op.f("ck_wage_deduction_note")),
        sa.CheckConstraint("amount > 0", name=op.f("ck_wage_deduction_amount")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["user_account.id"], name=op.f("fk_wage_deduction_created_by")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["wage_run.id"], name=op.f("fk_wage_deduction_run_id")),
        sa.ForeignKeyConstraint(
            ["worker_id"], ["worker.id"], name=op.f("fk_wage_deduction_worker_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_wage_deduction")),
        sa.UniqueConstraint(
            "run_id", "worker_id", "kind", name=op.f("uq_wage_deduction_run_id_worker_id_kind")
        ),
    )
    change_marks(MORE_MARKS, f"{IMPORTS}, 'bank'")
    rate = sa.table(
        "contribution_rate",
        sa.column("kind"),
        sa.column("percent"),
        sa.column("effective_from", sa.Date),
        sa.column("source_url"),
    )
    op.bulk_insert(
        rate,
        [
            {
                "kind": kind,
                "percent": percent,
                "effective_from": date.fromisoformat(start),
                "source_url": source,
            }
            for kind, percent, start, source in RATES
        ],
    )
    op.execute(
        """
        CREATE FUNCTION wage_run_is_locked() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status = 'APPROVED' THEN
                RAISE EXCEPTION 'an approved wage run is locked';
            END IF;
            RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER wage_run_locked BEFORE UPDATE OR DELETE ON wage_run "
        "FOR EACH ROW EXECUTE FUNCTION wage_run_is_locked()"
    )
    op.execute(
        """
        CREATE FUNCTION wage_row_is_locked() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'INSERT'
                AND (SELECT status FROM wage_run WHERE id = OLD.run_id) = 'APPROVED'
            THEN
                RAISE EXCEPTION 'an approved wage run is locked';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            IF (SELECT status FROM wage_run WHERE id = NEW.run_id) = 'APPROVED' THEN
                RAISE EXCEPTION 'an approved wage run is locked';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    for table in ("payslip", "wage_adjustment", "wage_deduction"):
        op.execute(
            f"CREATE TRIGGER {table}_locked BEFORE INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION wage_row_is_locked()"
        )


def downgrade() -> None:
    # Fails, on purpose, while weekly offs, holidays or bank imports are on record.
    change_marks(MARKS, IMPORTS)
    op.drop_table("wage_deduction")
    op.drop_table("wage_adjustment")
    op.drop_index("ix_payslip_worker_id", table_name="payslip")
    op.drop_table("payslip")
    op.drop_index("ix_wage_run_month", table_name="wage_run")
    op.drop_table("wage_run")
    op.drop_table("contribution_rate")
    op.drop_index(
        "uq_bank_account_waiting",
        table_name="bank_account",
        postgresql_where=sa.text("status = 'WAITING'"),
    )
    op.drop_index("ix_bank_account_worker", table_name="bank_account")
    op.drop_index("ix_bank_account_number", table_name="bank_account")
    op.drop_table("bank_account")
    op.execute("DROP FUNCTION wage_row_is_locked()")
    op.execute("DROP FUNCTION wage_run_is_locked()")
