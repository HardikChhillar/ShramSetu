"""invoices"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

RATES = "'EPF_WORKER', 'EPF_EMPLOYER', 'EPF_CHARGES', 'ESIC_WORKER', 'ESIC_EMPLOYER'"
IMPORTS = "'worker', 'industry', 'owner', 'assignment', 'bank'"
# UNVERIFIED until an admin compares it with the official notification.
GST_SOURCE = "https://tallysolutions.com/gst/hsn-code-9985-support-services-gst/"
# After issuing, only these may be filled in, and each only once.
LATER = "{irn,credit_number,credited_on,credited_by,credit_reason,credit_irn}"


def change_check(table: str, name: str, rule: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, rule)


def upgrade() -> None:
    op.create_table(
        "billing_seller",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("legal_name", sa.String(length=160), nullable=False),
        sa.Column("address", sa.String(length=300), nullable=False),
        sa.Column("gstin", sa.String(length=15), nullable=False),
        sa.Column("sac", sa.String(length=6), nullable=False),
        sa.Column("needs_irn", sa.Boolean(), nullable=False),
        sa.CheckConstraint("sac ~ '^[0-9]{6}$'", name=op.f("ck_billing_seller_sac")),
        sa.CheckConstraint("id = 1", name=op.f("ck_billing_seller_one_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_seller")),
    )
    op.create_table(
        "invoice_series",
        sa.Column("prefix", sa.String(length=2), nullable=False),
        sa.Column("year", sa.String(length=5), nullable=False),
        sa.Column("last", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("prefix", "year", name=op.f("pk_invoice_series")),
    )
    op.create_table(
        "billing_terms",
        sa.Column("industry_id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("legal_name", sa.String(length=160), nullable=False),
        sa.Column("address", sa.String(length=300), nullable=False),
        sa.Column("gstin", sa.String(length=15), nullable=False),
        sa.Column("margin_percent", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("worker_fee", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.CheckConstraint(
            "margin_percent BETWEEN 0 AND 100", name=op.f("ck_billing_terms_margin")
        ),
        sa.CheckConstraint("worker_fee BETWEEN 0 AND 10000", name=op.f("ck_billing_terms_fee")),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_billing_terms_area_id")),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_billing_terms_industry_id")
        ),
        sa.PrimaryKeyConstraint("industry_id", name=op.f("pk_billing_terms")),
    )
    op.create_table(
        "invoice",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("number", sa.String(length=16), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("industry_id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("issued_by", sa.Integer(), nullable=False),
        sa.Column("seller_name", sa.String(length=160), nullable=False),
        sa.Column("seller_address", sa.String(length=300), nullable=False),
        sa.Column("seller_gstin", sa.String(length=15), nullable=False),
        sa.Column("buyer_name", sa.String(length=160), nullable=False),
        sa.Column("buyer_address", sa.String(length=300), nullable=False),
        sa.Column("buyer_gstin", sa.String(length=15), nullable=False),
        sa.Column("sac", sa.String(length=6), nullable=False),
        sa.Column("margin_percent", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("worker_fee", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("gst_percent", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("people", sa.Integer(), nullable=False),
        sa.Column("wages", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("employer_epf", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("employer_esic", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("margin", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("fee", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("taxable", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("cgst", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("sgst", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("igst", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("total", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("needs_irn", sa.Boolean(), nullable=False),
        sa.Column("irn", sa.String(length=64), nullable=True),
        sa.Column("credit_number", sa.String(length=16), nullable=True),
        sa.Column("credited_on", sa.Date(), nullable=True),
        sa.Column("credited_by", sa.Integer(), nullable=True),
        sa.Column("credit_reason", sa.String(length=300), nullable=True),
        sa.Column("credit_irn", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("cgst = sgst AND (igst = 0 OR cgst = 0)", name=op.f("ck_invoice_tax")),
        sa.CheckConstraint(
            "credit_irn IS NULL OR credit_number IS NOT NULL", name=op.f("ck_invoice_credit_irn")
        ),
        sa.CheckConstraint(
            "num_nulls(credit_number, credited_on, credited_by, credit_reason) IN (0, 4)",
            name=op.f("ck_invoice_credit"),
        ),
        sa.CheckConstraint(
            "taxable = wages + employer_epf + employer_esic + margin + fee",
            name=op.f("ck_invoice_taxable"),
        ),
        sa.CheckConstraint("taxable > 0 AND wages >= 0", name=op.f("ck_invoice_positive")),
        sa.CheckConstraint("total = taxable + cgst + sgst + igst", name=op.f("ck_invoice_total")),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_invoice_area_id")),
        sa.ForeignKeyConstraint(
            ["credited_by"], ["user_account.id"], name=op.f("fk_invoice_credited_by")
        ),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_invoice_industry_id")
        ),
        sa.ForeignKeyConstraint(
            ["issued_by"], ["user_account.id"], name=op.f("fk_invoice_issued_by")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["wage_run.id"], name=op.f("fk_invoice_run_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice")),
        sa.UniqueConstraint("credit_irn", name=op.f("uq_invoice_credit_irn")),
        sa.UniqueConstraint("credit_number", name=op.f("uq_invoice_credit_number")),
        sa.UniqueConstraint("irn", name=op.f("uq_invoice_irn")),
        sa.UniqueConstraint("number", name=op.f("uq_invoice_number")),
    )
    op.create_index("ix_invoice_industry", "invoice", ["industry_id", "month"], unique=False)
    op.create_index("ix_invoice_month", "invoice", ["month"], unique=False)
    op.create_index(
        "uq_invoice_run",
        "invoice",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("credit_number IS NULL"),
    )
    op.execute(
        f"""
        CREATE FUNCTION invoice_is_locked() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE'
                OR to_jsonb(NEW) - '{LATER}'::text[] <> to_jsonb(OLD) - '{LATER}'::text[]
                OR (OLD.irn IS NOT NULL AND NEW.irn IS DISTINCT FROM OLD.irn)
                OR (OLD.credit_irn IS NOT NULL AND NEW.credit_irn IS DISTINCT FROM OLD.credit_irn)
                OR (OLD.credit_number IS NOT NULL AND
                    (NEW.credit_number, NEW.credited_on, NEW.credited_by, NEW.credit_reason)
                    IS DISTINCT FROM
                    (OLD.credit_number, OLD.credited_on, OLD.credited_by, OLD.credit_reason))
            THEN
                RAISE EXCEPTION 'an issued invoice is locked';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER invoice_locked BEFORE UPDATE OR DELETE ON invoice "
        "FOR EACH ROW EXECUTE FUNCTION invoice_is_locked()"
    )
    change_check("contribution_rate", "kind", f"kind IN ({RATES}, 'GST')")
    change_check("import_batch", "kind", f"kind IN ({IMPORTS}, 'terms')")
    op.get_bind().execute(
        sa.text(
            "INSERT INTO contribution_rate (kind, percent, effective_from, source_url) "
            "VALUES ('GST', 18, '2017-07-01', :source)"
        ),
        {"source": GST_SOURCE},
    )


def downgrade() -> None:
    op.execute("DELETE FROM contribution_rate WHERE kind = 'GST'")
    change_check("contribution_rate", "kind", f"kind IN ({RATES})")
    # Fails, on purpose, while imports of billing details are on record.
    change_check("import_batch", "kind", f"kind IN ({IMPORTS})")
    op.drop_index(
        "uq_invoice_run", table_name="invoice", postgresql_where=sa.text("credit_number IS NULL")
    )
    op.drop_index("ix_invoice_month", table_name="invoice")
    op.drop_index("ix_invoice_industry", table_name="invoice")
    op.drop_table("invoice")
    op.drop_table("billing_terms")
    op.drop_table("invoice_series")
    op.drop_table("billing_seller")
    op.execute("DROP FUNCTION invoice_is_locked()")
