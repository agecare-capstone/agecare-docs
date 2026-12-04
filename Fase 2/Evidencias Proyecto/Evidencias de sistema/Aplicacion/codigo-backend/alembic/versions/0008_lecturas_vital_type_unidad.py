"""vital_readings: columnas según el modelo acordado (DAC05-179)

- type pasa a llamarse vital_type (VARCHAR(50)); source pasa a VARCHAR(50).
- value y value_secondary pasan de FLOAT a NUMERIC(8,2). Son 8 dígitos y no 6 porque
  los pasos diarios superan 9.999.
- Nueva columna unit (VARCHAR(20) NOT NULL), rellenada según el tipo de vital.

La tabla está particionada por mes: los ALTER sobre la tabla padre se aplican también a
las particiones. Los índices y la restricción única se actualizan solos con el cambio de
nombre; solo hay que recrear el CHECK de tipos, cuyo nombre depende de la columna.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-05 19:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VITAL_TYPES = (
    "heart_rate", "spo2", "sleep", "steps", "sedentary_min", "fall_event", "blood_pressure", "temperature", "glucose",
)  # fmt: skip
UNITS = {
    "heart_rate": "bpm", "spo2": "%", "sleep": "h", "steps": "pasos", "sedentary_min": "min",
    "fall_event": "eventos", "blood_pressure": "mmHg", "temperature": "°C", "glucose": "mg/dL",
}  # fmt: skip


def _types_in(column: str) -> str:
    return f"{column} IN ({', '.join(repr(t) for t in VITAL_TYPES)})"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_vital_readings_type"), "vital_readings", type_="check")
    op.alter_column("vital_readings", "type", type_=sa.String(50), existing_nullable=False)
    op.alter_column("vital_readings", "type", new_column_name="vital_type")
    op.alter_column("vital_readings", "source", type_=sa.String(50), existing_nullable=False)
    for column, nullable in (("value", False), ("value_secondary", True)):
        op.alter_column(
            "vital_readings",
            column,
            type_=sa.Numeric(8, 2),
            existing_type=sa.Float(),
            existing_nullable=nullable,
            postgresql_using=f"round({column}::numeric, 2)",
        )

    op.add_column("vital_readings", sa.Column("unit", sa.String(20), nullable=True))
    cases = " ".join(f"WHEN '{t}' THEN '{u}'" for t, u in UNITS.items())
    op.execute(f"UPDATE vital_readings SET unit = CASE vital_type {cases} ELSE '' END")
    op.alter_column("vital_readings", "unit", nullable=False, existing_type=sa.String(20))

    op.create_check_constraint("vital_type", "vital_readings", _types_in("vital_type"))


def downgrade() -> None:
    op.drop_constraint(op.f("ck_vital_readings_vital_type"), "vital_readings", type_="check")
    op.drop_column("vital_readings", "unit")
    for column, nullable in (("value", False), ("value_secondary", True)):
        op.alter_column(
            "vital_readings",
            column,
            type_=sa.Float(),
            existing_type=sa.Numeric(8, 2),
            existing_nullable=nullable,
        )
    op.alter_column("vital_readings", "source", type_=sa.String(10), existing_nullable=False)
    op.alter_column("vital_readings", "vital_type", new_column_name="type")
    op.alter_column("vital_readings", "type", type_=sa.String(20), existing_nullable=False)
    op.create_check_constraint("type", "vital_readings", _types_in("type"))
