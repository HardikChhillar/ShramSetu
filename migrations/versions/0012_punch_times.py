"""punch times on the roster"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("in_at", "out_at"):
        op.add_column("roster_entry", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        UPDATE roster_entry r SET in_at = p.in_at, out_at = p.out_at
        FROM (
            SELECT roster_entry_id,
                max(at) FILTER (WHERE kind = 'IN') AS in_at,
                max(at) FILTER (WHERE kind = 'OUT') AS out_at
            FROM punch GROUP BY roster_entry_id
        ) p
        WHERE p.roster_entry_id = r.id
        """
    )
    # A trigger, so that no way of adding punches can forget it.
    op.execute(
        """
        CREATE FUNCTION copy_punch_time() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                UPDATE roster_entry SET
                    in_at = CASE WHEN OLD.kind = 'IN' THEN NULL ELSE in_at END,
                    out_at = CASE WHEN OLD.kind = 'OUT' THEN NULL ELSE out_at END
                WHERE id = OLD.roster_entry_id;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                UPDATE roster_entry SET
                    in_at = CASE WHEN NEW.kind = 'IN' THEN NEW.at ELSE in_at END,
                    out_at = CASE WHEN NEW.kind = 'OUT' THEN NEW.at ELSE out_at END
                WHERE id = NEW.roster_entry_id;
            END IF;
            RETURN NULL;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER punch_time_copied AFTER INSERT OR UPDATE OR DELETE ON punch "
        "FOR EACH ROW EXECUTE FUNCTION copy_punch_time()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER punch_time_copied ON punch")
    op.execute("DROP FUNCTION copy_punch_time()")
    op.drop_column("roster_entry", "out_at")
    op.drop_column("roster_entry", "in_at")
