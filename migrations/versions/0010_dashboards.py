"""dashboards"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "attendance_sheet",
        sa.Column("people_due", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "attendance_sheet",
        sa.Column("people_worked", sa.Numeric(6, 1), server_default="0", nullable=False),
    )
    op.execute(
        """
        UPDATE attendance_sheet s SET people_due = t.due, people_worked = t.worked
        FROM (
            SELECT sheet_id,
                count(*) FILTER (WHERE status IN ('PRESENT', 'HALF_DAY', 'ABSENT')) AS due,
                count(*) FILTER (WHERE status = 'PRESENT')
                    + count(*) FILTER (WHERE status = 'HALF_DAY') * 0.5 AS worked
            FROM attendance GROUP BY sheet_id
        ) t
        WHERE t.sheet_id = s.id AND s.status = 'APPROVED'
        """
    )


def downgrade() -> None:
    op.drop_column("attendance_sheet", "people_worked")
    op.drop_column("attendance_sheet", "people_due")
