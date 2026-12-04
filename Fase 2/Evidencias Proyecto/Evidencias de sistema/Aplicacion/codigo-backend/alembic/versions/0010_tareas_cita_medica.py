"""daily_tasks: categoría appointment (cita médica) para la agenda del adulto mayor

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-09 18:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW = "category IN ('meal', 'hygiene', 'activity', 'appointment', 'other')"
OLD = "category IN ('meal', 'hygiene', 'activity', 'other')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_daily_tasks_category"), "daily_tasks", type_="check")
    op.create_check_constraint(op.f("ck_daily_tasks_category"), "daily_tasks", NEW)


def downgrade() -> None:
    op.execute("UPDATE daily_tasks SET category = 'other' WHERE category = 'appointment'")
    op.drop_constraint(op.f("ck_daily_tasks_category"), "daily_tasks", type_="check")
    op.create_check_constraint(op.f("ck_daily_tasks_category"), "daily_tasks", OLD)
