"""umbrales: rango secundario para la presión diastólica (DAC05-196)

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-03 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("vital_thresholds", sa.Column("min_secondary", sa.Float(), nullable=True))
    op.add_column("vital_thresholds", sa.Column("max_secondary", sa.Float(), nullable=True))
    op.create_check_constraint(
        op.f("ck_vital_thresholds_range_secondary"),
        "vital_thresholds",
        "min_secondary IS NULL OR max_secondary IS NULL OR min_secondary <= max_secondary",
    )
    # Pacientes existentes: diastólica máxima por defecto, igual que al crear un paciente.
    op.execute("UPDATE vital_thresholds SET max_secondary = 90 WHERE type = 'blood_pressure'")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_vital_thresholds_range_secondary"), "vital_thresholds", type_="check")
    op.drop_column("vital_thresholds", "max_secondary")
    op.drop_column("vital_thresholds", "min_secondary")
