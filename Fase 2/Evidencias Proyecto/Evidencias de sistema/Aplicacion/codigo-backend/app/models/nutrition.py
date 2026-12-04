"""Alimentación e hidratación del adulto mayor (DAC05-95)."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, check_in, pk
from app.models.domains import FLUID_KINDS, MEAL_TYPES


class MealLog(Base):
    """Una comida registrada por la cuidadora, con cuánto comió (0 a 100 %)."""

    __tablename__ = "meal_logs"
    __table_args__ = (
        Index("ix_meal_logs_patient_logged", "patient_id", text("logged_at DESC")),
        check_in("meal_type", MEAL_TYPES),
        CheckConstraint("percent_eaten BETWEEN 0 AND 100", name="percent_eaten"),
    )

    id: Mapped[uuid.UUID] = pk("meal_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL"))
    meal_type: Mapped[str] = mapped_column(String(10), nullable=False)
    percent_eaten: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    logged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FluidLog(Base):
    """Líquido que tomó el paciente (un vaso = glass_ml de la configuración)."""

    __tablename__ = "fluid_logs"
    __table_args__ = (
        Index("ix_fluid_logs_patient_logged", "patient_id", text("logged_at DESC")),
        check_in("kind", FLUID_KINDS),
        CheckConstraint("amount_ml BETWEEN 1 AND 2000", name="amount_ml"),
    )

    id: Mapped[uuid.UUID] = pk("fluid_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL"))
    amount_ml: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    logged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class NutritionSettings(Base):
    """Meta diaria de líquidos y aviso opcional cuando pasan X horas sin registrar ingesta."""

    __tablename__ = "nutrition_settings"
    __table_args__ = (
        CheckConstraint("hydration_goal_ml BETWEEN 250 AND 5000", name="hydration_goal_ml"),
        CheckConstraint("glass_ml BETWEEN 50 AND 1000", name="glass_ml"),
        CheckConstraint("no_intake_alert_hours IS NULL OR no_intake_alert_hours BETWEEN 1 AND 24", name="alert_hours"),
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), primary_key=True
    )
    hydration_goal_ml: Mapped[int] = mapped_column(Integer, nullable=False, default=1500, server_default="1500")
    glass_ml: Mapped[int] = mapped_column(Integer, nullable=False, default=250, server_default="250")
    # None = aviso apagado.
    no_intake_alert_hours: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
