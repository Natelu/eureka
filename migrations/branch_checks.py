"""Keep the sibling branch's allowed values during upgrades from either released head."""
from alembic import op
from sqlalchemy import text


def sibling_values(table, column, values):
    # Only add fixed, known literals already present in the other branch's constraint.
    existing = op.get_bind().execute(text("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = to_regclass(:table) AND conname = :name
    """), {"table": "public." + table, "name": f"{table}_{column}_check"}).scalar_one()
    return "".join(f",'{value}'" for value in values if f"'{value}'" in existing)
