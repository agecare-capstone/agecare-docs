"""observations: gravedad (low/medium/high) y categoría skin (Lesión/Piel)

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-16 22:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW = "category IN ('mood', 'appetite', 'sleep', 'hygiene', 'activity', 'incident_note', 'skin', 'general')"
OLD = "category IN ('mood', 'appetite', 'sleep', 'hygiene', 'activity', 'incident_note', 'general')"


def upgrade() -> None:
    op.add_column("observations", sa.Column("severity", sa.String(length=10), nullable=True))
    op.create_check_constraint(op.f("ck_observations_severity"), "observations", "severity IN ('low', 'medium', 'high')")
    op.drop_constraint(op.f("ck_observations_category"), "observations", type_="check")
    op.create_check_constraint(op.f("ck_observations_category"), "observations", NEW)


def downgrade() -> None:
    op.execute("UPDATE observations SET category = 'general' WHERE category = 'skin'")
    op.drop_constraint(op.f("ck_observations_category"), "observations", type_="check")
    op.create_check_constraint(op.f("ck_observations_category"), "observations", OLD)
    op.drop_constraint(op.f("ck_observations_severity"), "observations", type_="check")
    op.drop_column("observations", "severity")
