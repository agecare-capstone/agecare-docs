"""alert_thresholds: la clave primaria se llama id (DAC05-198)

Solo cambia el nombre de la columna; el nombre de la restricción (pk_alert_thresholds)
no depende de la columna, así que se mantiene.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-05 18:30:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("alert_thresholds", "threshold_id", new_column_name="id")


def downgrade() -> None:
    op.alter_column("alert_thresholds", "id", new_column_name="threshold_id")
