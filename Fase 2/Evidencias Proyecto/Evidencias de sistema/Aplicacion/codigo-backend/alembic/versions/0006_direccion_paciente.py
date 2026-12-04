"""pacientes: domicilio para la pantalla de emergencia por caída (DAC05-84)

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-05 01:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("patients", sa.Column("address", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("patients", "address")
