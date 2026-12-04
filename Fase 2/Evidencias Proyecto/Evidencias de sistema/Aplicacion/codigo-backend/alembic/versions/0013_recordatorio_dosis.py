"""Recordatorio a la hora de la toma: marca de envío por dosis

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-20 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Cuándo se avisó la toma al adulto mayor y a la cuidadora (evita repetir el aviso).
    op.add_column("scheduled_doses", sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("scheduled_doses", "reminder_sent_at")
