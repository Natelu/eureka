"""Join both histories and count successful runtime openers without a help card."""
from alembic import op

revision = "0069_merge_ops_heads"
down_revision = ("0064_legacy_clear_history", "0068_ops_outcomes")
branch_labels = None
depends_on = None


def _outcomes():
    # Reuse the frozen SQL for the view only, preserving its grants and security barrier.
    previous = op.get_context().script.get_revision("0068_ops_outcomes").module
    return previous.DDL[previous.DDL.index("CREATE OR REPLACE VIEW eureka_ops.outcomes"):]


def upgrade():
    old = "CASE WHEN d.is_help AND"
    sql = _outcomes()
    if sql.count(old) != 1:
        raise RuntimeError("Unexpected 0068 outcomes definition")
    op.execute(sql.replace(old, """CASE WHEN t.status='SUCCEEDED' AND m.stage='routing'
               AND m.code IN ('greeting','capability') THEN m.code
           WHEN d.is_help AND"""))


def downgrade():
    op.execute(_outcomes())
