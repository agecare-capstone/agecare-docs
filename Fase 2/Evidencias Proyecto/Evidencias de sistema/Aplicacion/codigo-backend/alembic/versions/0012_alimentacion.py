"""Alimentación e hidratación (DAC05-95): comidas, líquidos, configuración y alerta no_intake

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-19 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_TYPES = "'fall', 'vital_out_of_range', 'missed_dose', 'sos', 'wearable_offline'"
NEW_TYPES = OLD_TYPES + ", 'no_intake'"


def _alert_types(values: str) -> None:
    op.drop_constraint(op.f("ck_alerts_type"), "alerts", type_="check")
    op.create_check_constraint(op.f("ck_alerts_type"), "alerts", f"type IN ({values})")
    op.drop_constraint(op.f("ck_notification_settings_alert_type"), "notification_settings", type_="check")
    op.create_check_constraint(op.f("ck_notification_settings_alert_type"), "notification_settings", f"alert_type IN ({values})")


def upgrade() -> None:
    op.create_table(
        "meal_logs",
        sa.Column("meal_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column("author_id", sa.UUID(), nullable=True),
        sa.Column("meal_type", sa.String(length=10), nullable=False),
        sa.Column("percent_eaten", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("logged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("meal_type IN ('breakfast', 'lunch', 'dinner', 'snack')", name=op.f("ck_meal_logs_meal_type")),
        sa.CheckConstraint("percent_eaten BETWEEN 0 AND 100", name=op.f("ck_meal_logs_percent_eaten")),
        sa.ForeignKeyConstraint(["author_id"], ["users.user_id"], name=op.f("fk_meal_logs_author_id_users"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patients.patient_id"], name=op.f("fk_meal_logs_patient_id_patients"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("meal_id", name=op.f("pk_meal_logs")),
    )
    op.create_index("ix_meal_logs_patient_logged", "meal_logs", ["patient_id", sa.text("logged_at DESC")], unique=False)

    op.create_table(
        "fluid_logs",
        sa.Column("fluid_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column("author_id", sa.UUID(), nullable=True),
        sa.Column("amount_ml", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("logged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('water', 'juice', 'tea', 'milk', 'soup', 'other')", name=op.f("ck_fluid_logs_kind")),
        sa.CheckConstraint("amount_ml BETWEEN 1 AND 2000", name=op.f("ck_fluid_logs_amount_ml")),
        sa.ForeignKeyConstraint(
            ["author_id"], ["users.user_id"], name=op.f("fk_fluid_logs_author_id_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patients.patient_id"], name=op.f("fk_fluid_logs_patient_id_patients"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("fluid_id", name=op.f("pk_fluid_logs")),
    )
    op.create_index("ix_fluid_logs_patient_logged", "fluid_logs", ["patient_id", sa.text("logged_at DESC")], unique=False)

    op.create_table(
        "nutrition_settings",
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column("hydration_goal_ml", sa.Integer(), server_default="1500", nullable=False),
        sa.Column("glass_ml", sa.Integer(), server_default="250", nullable=False),
        sa.Column("no_intake_alert_hours", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("hydration_goal_ml BETWEEN 250 AND 5000", name=op.f("ck_nutrition_settings_hydration_goal_ml")),
        sa.CheckConstraint("glass_ml BETWEEN 50 AND 1000", name=op.f("ck_nutrition_settings_glass_ml")),
        sa.CheckConstraint(
            "no_intake_alert_hours IS NULL OR no_intake_alert_hours BETWEEN 1 AND 24",
            name=op.f("ck_nutrition_settings_alert_hours"),
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"],
            ["patients.patient_id"],
            name=op.f("fk_nutrition_settings_patient_id_patients"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("patient_id", name=op.f("pk_nutrition_settings")),
    )

    _alert_types(NEW_TYPES)


def downgrade() -> None:
    op.execute("DELETE FROM alerts WHERE type = 'no_intake'")
    op.execute("DELETE FROM notification_settings WHERE alert_type = 'no_intake'")
    _alert_types(OLD_TYPES)
    op.drop_table("nutrition_settings")
    op.drop_index("ix_fluid_logs_patient_logged", table_name="fluid_logs")
    op.drop_table("fluid_logs")
    op.drop_index("ix_meal_logs_patient_logged", table_name="meal_logs")
    op.drop_table("meal_logs")
