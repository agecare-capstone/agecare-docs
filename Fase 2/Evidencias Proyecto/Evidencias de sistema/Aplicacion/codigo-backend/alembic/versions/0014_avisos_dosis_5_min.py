"""Avisos 5 minutos antes y 5 minutos después de la toma: marcas de envío por dosis

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-23 22:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Cuándo se avisó a la cuidadora y a la familia 5 min antes de la toma, y 5 min después
    # si seguía sin confirmar (evita repetir cada aviso).
    op.add_column("scheduled_doses", sa.Column("pre_reminder_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("scheduled_doses", sa.Column("late_reminder_sent_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("scheduled_doses", "late_reminder_sent_at")
    op.drop_column("scheduled_doses", "pre_reminder_sent_at")
