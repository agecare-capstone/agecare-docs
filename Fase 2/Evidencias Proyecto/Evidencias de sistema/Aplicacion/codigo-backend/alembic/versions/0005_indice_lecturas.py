"""lecturas: índice (patient_id, measured_at DESC) para el semáforo de 24 horas (DAC05-179)

vital_readings está particionada: el índice se crea en la tabla padre y Postgres lo
propaga a cada partición.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-05 00:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_vital_readings_patient_measured", "vital_readings", ["patient_id", sa.text("measured_at DESC")], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_vital_readings_patient_measured", table_name="vital_readings")
