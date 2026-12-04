"""umbrales: tabla alert_thresholds con niveles de advertencia y críticos (DAC05-198)

La tabla vital_thresholds pasa a llamarse alert_thresholds y conserva sus datos:
type -> vital_type, min_value/max_value -> min_warning/max_warning (NUMERIC(6,2)) y se
agregan min_critical/max_critical. Los críticos se rellenan con los valores que antes
estaban fijos en el código (pulso < 40 o > 140, SpO2 < 88).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-04 23:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD, NEW = "vital_thresholds", "alert_thresholds"
VITAL_TYPES = (
    "('heart_rate', 'spo2', 'sleep', 'steps', 'sedentary_min', 'fall_event', 'blood_pressure', 'temperature', 'glucose')"
)
# Restricciones con nombre fijo que solo cambian de prefijo.
RENAMED = ("pk_{}", "uq_{}_patient_id", "fk_{}_patient_id_patients", "fk_{}_updated_by_users")
NUMBER = sa.Numeric(6, 2)

NEW_CHECKS = {
    "vital_type": f"vital_type IN {VITAL_TYPES}",
    "not_empty": "min_warning IS NOT NULL OR max_warning IS NOT NULL",
    "range": "min_warning IS NULL OR max_warning IS NULL OR min_warning <= max_warning",
    "range_critical": "min_critical IS NULL OR max_critical IS NULL OR min_critical <= max_critical",
    "min_critical": "min_critical IS NULL OR min_warning IS NULL OR min_critical <= min_warning",
    "max_critical": "max_critical IS NULL OR max_warning IS NULL OR max_critical >= max_warning",
    "range_secondary": "min_secondary IS NULL OR max_secondary IS NULL OR min_secondary <= max_secondary",
}
OLD_CHECKS = {
    "type": f"type IN {VITAL_TYPES}",
    "not_empty": "min_value IS NOT NULL OR max_value IS NOT NULL",
    "range": "min_value IS NULL OR max_value IS NULL OR min_value <= max_value",
    "range_secondary": "min_secondary IS NULL OR max_secondary IS NULL OR min_secondary <= max_secondary",
}


def upgrade() -> None:
    for name in OLD_CHECKS:
        op.drop_constraint(op.f(f"ck_{OLD}_{name}"), OLD, type_="check")
    op.rename_table(OLD, NEW)
    for pattern in RENAMED:
        op.execute(f"ALTER TABLE {NEW} RENAME CONSTRAINT {pattern.format(OLD)} TO {pattern.format(NEW)}")

    # Primero el tipo y luego el nombre: USING se refiere a la columna con su nombre actual.
    op.alter_column(NEW, "type", type_=sa.String(50), existing_nullable=False)
    op.alter_column(NEW, "type", new_column_name="vital_type")
    for old, new in (("min_value", "min_warning"), ("max_value", "max_warning")):
        op.alter_column(NEW, old, type_=NUMBER, postgresql_using=f"{old}::numeric(6,2)")
        op.alter_column(NEW, old, new_column_name=new)
    op.add_column(NEW, sa.Column("min_critical", NUMBER, nullable=True))
    op.add_column(NEW, sa.Column("max_critical", NUMBER, nullable=True))
    op.alter_column(NEW, "updated_at", server_default=sa.func.now(), existing_nullable=False)

    # Mismo comportamiento que antes para los pacientes existentes, si el umbral lo permite.
    op.execute(
        f"UPDATE {NEW} SET min_critical = 40 WHERE vital_type = 'heart_rate' AND (min_warning IS NULL OR min_warning >= 40)"
    )
    op.execute(
        f"UPDATE {NEW} SET max_critical = 140 WHERE vital_type = 'heart_rate' AND (max_warning IS NULL OR max_warning <= 140)"
    )
    op.execute(f"UPDATE {NEW} SET min_critical = 88 WHERE vital_type = 'spo2' AND (min_warning IS NULL OR min_warning >= 88)")

    for name, condition in NEW_CHECKS.items():
        op.create_check_constraint(op.f(f"ck_{NEW}_{name}"), NEW, condition)


def downgrade() -> None:
    for name in NEW_CHECKS:
        op.drop_constraint(op.f(f"ck_{NEW}_{name}"), NEW, type_="check")
    op.alter_column(NEW, "updated_at", server_default=None, existing_nullable=False)
    op.drop_column(NEW, "max_critical")
    op.drop_column(NEW, "min_critical")
    for old, new in (("min_value", "min_warning"), ("max_value", "max_warning")):
        op.alter_column(NEW, new, type_=sa.Float(), postgresql_using=f"{new}::double precision")
        op.alter_column(NEW, new, new_column_name=old)
    op.alter_column(NEW, "vital_type", type_=sa.String(20), existing_nullable=False)
    op.alter_column(NEW, "vital_type", new_column_name="type")

    for pattern in RENAMED:
        op.execute(f"ALTER TABLE {NEW} RENAME CONSTRAINT {pattern.format(NEW)} TO {pattern.format(OLD)}")
    op.rename_table(NEW, OLD)
    for name, condition in OLD_CHECKS.items():
        op.create_check_constraint(op.f(f"ck_{OLD}_{name}"), OLD, condition)
