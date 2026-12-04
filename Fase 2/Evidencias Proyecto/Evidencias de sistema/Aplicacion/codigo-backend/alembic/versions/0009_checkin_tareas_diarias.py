"""check-in de turno de la cuidadora y tareas diarias (DAC05-203)

- Nueva tabla caregiver_checkins: entrada y salida de turno, con un solo turno abierto por
  cuidadora y paciente (índice único parcial).
- care_tasks pasa a llamarse daily_tasks: la PK se llama id, time_of_day pasa a
  scheduled_time, category crece a VARCHAR(50) y se agregan status (pending/completed/
  skipped), completed_at y completed_by con el último estado marcado. Se rellenan con el
  último día marcado de care_task_completions.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-05 23:20:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RENAMED_CONSTRAINTS = [
    ("pk_care_tasks", "pk_daily_tasks"),
    ("ck_care_tasks_category", "ck_daily_tasks_category"),
    ("ck_care_tasks_recurrence", "ck_daily_tasks_recurrence"),
    ("fk_care_tasks_created_by_users", "fk_daily_tasks_created_by_users"),
    ("fk_care_tasks_patient_id_patients", "fk_daily_tasks_patient_id_patients"),
]


def _rename_constraints(table: str, pairs: list[tuple[str, str]]) -> None:
    for old, new in pairs:
        op.execute(f"ALTER TABLE {table} RENAME CONSTRAINT {old} TO {new}")


def upgrade() -> None:
    op.create_table(
        "caregiver_checkins",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("caregiver_id", sa.UUID(), nullable=False),
        sa.Column("patient_id", sa.UUID(), nullable=False),
        sa.Column("check_in_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("check_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("check_out_at IS NULL OR check_out_at >= check_in_at", name=op.f("ck_caregiver_checkins_order")),
        sa.ForeignKeyConstraint(
            ["caregiver_id"], ["users.user_id"], name=op.f("fk_caregiver_checkins_caregiver_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"],
            ["patients.patient_id"],
            name=op.f("fk_caregiver_checkins_patient_id_patients"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_caregiver_checkins")),
    )
    op.create_index(
        "ix_caregiver_checkins_caregiver_checkin", "caregiver_checkins", ["caregiver_id", "check_in_at"], unique=False
    )
    op.create_index(
        "uq_caregiver_checkins_open",
        "caregiver_checkins",
        ["caregiver_id", "patient_id"],
        unique=True,
        postgresql_where=sa.text("check_out_at IS NULL"),
    )

    op.rename_table("care_tasks", "daily_tasks")
    _rename_constraints("daily_tasks", RENAMED_CONSTRAINTS)
    op.execute("ALTER INDEX ix_care_tasks_patient_id RENAME TO ix_daily_tasks_patient_id")
    op.execute(
        "ALTER TABLE care_task_completions RENAME CONSTRAINT fk_care_task_completions_task_id_care_tasks "
        "TO fk_care_task_completions_task_id_daily_tasks"
    )
    op.alter_column("daily_tasks", "task_id", new_column_name="id")
    op.alter_column("daily_tasks", "time_of_day", new_column_name="scheduled_time")
    op.alter_column("daily_tasks", "category", type_=sa.String(50), existing_nullable=False)

    op.add_column("daily_tasks", sa.Column("status", sa.String(20), server_default="pending", nullable=False))
    op.add_column("daily_tasks", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("daily_tasks", sa.Column("completed_by", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_daily_tasks_completed_by_users"),
        "daily_tasks",
        "users",
        ["completed_by"],
        ["user_id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(op.f("ck_daily_tasks_status"), "daily_tasks", "status IN ('pending', 'completed', 'skipped')")
    op.create_index("ix_daily_tasks_patient_scheduled", "daily_tasks", ["patient_id", "scheduled_time"], unique=False)

    # Último estado marcado de cada tarea (done -> completed).
    op.execute(
        """
        UPDATE daily_tasks t
        SET status = CASE c.status WHEN 'done' THEN 'completed' ELSE c.status END,
            completed_at = c.done_at,
            completed_by = c.done_by
        FROM (
            SELECT DISTINCT ON (task_id) task_id, status, done_at, done_by
            FROM care_task_completions
            ORDER BY task_id, task_date DESC
        ) c
        WHERE c.task_id = t.id
        """
    )


def downgrade() -> None:
    op.drop_index("ix_daily_tasks_patient_scheduled", table_name="daily_tasks")
    op.drop_constraint(op.f("ck_daily_tasks_status"), "daily_tasks", type_="check")
    op.drop_constraint(op.f("fk_daily_tasks_completed_by_users"), "daily_tasks", type_="foreignkey")
    op.drop_column("daily_tasks", "completed_by")
    op.drop_column("daily_tasks", "completed_at")
    op.drop_column("daily_tasks", "status")
    op.alter_column("daily_tasks", "category", type_=sa.String(15), existing_nullable=False)
    op.alter_column("daily_tasks", "scheduled_time", new_column_name="time_of_day")
    op.alter_column("daily_tasks", "id", new_column_name="task_id")
    op.execute(
        "ALTER TABLE care_task_completions RENAME CONSTRAINT fk_care_task_completions_task_id_daily_tasks "
        "TO fk_care_task_completions_task_id_care_tasks"
    )
    op.execute("ALTER INDEX ix_daily_tasks_patient_id RENAME TO ix_care_tasks_patient_id")
    _rename_constraints("daily_tasks", [(new, old) for old, new in RENAMED_CONSTRAINTS])
    op.rename_table("daily_tasks", "care_tasks")

    op.drop_index("uq_caregiver_checkins_open", table_name="caregiver_checkins")
    op.drop_index("ix_caregiver_checkins_caregiver_checkin", table_name="caregiver_checkins")
    op.drop_table("caregiver_checkins")
