"""Vitals, umbrales, medicamentos, horarios y dosis (secciones 5 y 6)."""

import uuid
from datetime import date, datetime, time
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, check_in, pk, sync_children
from app.models.domains import DOSE_STATUS, VITAL_SOURCES, VITAL_TYPES, VITAL_UNITS

if TYPE_CHECKING:
    from app.models.patients import Patient

# Lecturas con dos decimales; se leen como float (no Decimal) para operar con ellas.
# 8 dígitos y no 6: los pasos diarios superan 9.999 (DAC05-179).
READING_NUMBER = Numeric(8, 2, asdecimal=False)


def _unit_for_type(context) -> str:
    """Unidad por defecto según el tipo de vital, si quien inserta no la indica."""
    params = context.get_current_parameters()
    return VITAL_UNITS.get(params.get("vital_type") or params.get("type"), "")


class VitalReading(Base):
    """Lecturas de vitals. Tabla particionada por mes (measured_at); por eso la PK y la
    restricción única incluyen measured_at (ver migración inicial)."""

    __tablename__ = "vital_readings"
    __table_args__ = (
        PrimaryKeyConstraint("reading_id", "measured_at"),
        UniqueConstraint("patient_id", "vital_type", "measured_at", "source"),
        # También cubre las búsquedas por (patient_id, vital_type): son sus primeras columnas.
        Index("ix_vital_readings_patient_type_measured", "patient_id", "vital_type", text("measured_at DESC")),
        # Semáforo de las últimas 24 horas: todas las lecturas recientes de un paciente (DAC05-179).
        Index("ix_vital_readings_patient_measured", "patient_id", text("measured_at DESC")),
        check_in("vital_type", VITAL_TYPES),
        check_in("source", VITAL_SOURCES),
        {"postgresql_partition_by": "RANGE (measured_at)"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        "reading_id", UUID(as_uuid=True), default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False
    )
    # En el código se sigue llamando type; en la base es vital_type (DAC05-179).
    type: Mapped[str] = mapped_column("vital_type", String(50), nullable=False)
    value: Mapped[float] = mapped_column(READING_NUMBER, nullable=False)
    value_secondary: Mapped[float | None] = mapped_column(READING_NUMBER)
    unit: Mapped[str] = mapped_column(String(20), nullable=False, default=_unit_for_type)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    # Datos extra del fabricante: estructura variable según el dispositivo (excepción documentada).
    meta: Mapped[dict | None] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    patient: Mapped["Patient"] = relationship(lazy="raise")


# Valores con dos decimales; se leen como float (no Decimal) para operar con las lecturas.
THRESHOLD_NUMBER = Numeric(6, 2, asdecimal=False)


class VitalThreshold(Base):
    """Umbrales de alerta por paciente y vital (tabla alert_thresholds, DAC05-198).

    Fuera del rango de advertencia (min_warning/max_warning) se genera una alerta de
    advertencia; fuera del rango crítico, una alerta crítica. En el código y en la API los
    valores de advertencia se siguen llamando min_value/max_value."""

    __tablename__ = "alert_thresholds"
    __table_args__ = (
        UniqueConstraint("patient_id", "vital_type"),
        check_in("vital_type", VITAL_TYPES),
        CheckConstraint("min_warning IS NOT NULL OR max_warning IS NOT NULL", name="not_empty"),
        CheckConstraint("min_warning IS NULL OR max_warning IS NULL OR min_warning <= max_warning", name="range"),
        CheckConstraint(
            "min_critical IS NULL OR max_critical IS NULL OR min_critical <= max_critical", name="range_critical"
        ),
        # El rango crítico queda por fuera del de advertencia.
        CheckConstraint(
            "min_critical IS NULL OR min_warning IS NULL OR min_critical <= min_warning", name="min_critical"
        ),
        CheckConstraint(
            "max_critical IS NULL OR max_warning IS NULL OR max_critical >= max_warning", name="max_critical"
        ),
        CheckConstraint(
            "min_secondary IS NULL OR max_secondary IS NULL OR min_secondary <= max_secondary", name="range_secondary"
        ),
    )

    id: Mapped[uuid.UUID] = pk("id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column("vital_type", String(50), nullable=False)
    min_value: Mapped[float | None] = mapped_column("min_warning", THRESHOLD_NUMBER)
    max_value: Mapped[float | None] = mapped_column("max_warning", THRESHOLD_NUMBER)
    min_critical: Mapped[float | None] = mapped_column(THRESHOLD_NUMBER)
    max_critical: Mapped[float | None] = mapped_column(THRESHOLD_NUMBER)
    # Rango del valor secundario: la diastólica en la presión arterial (DAC05-196).
    min_secondary: Mapped[float | None] = mapped_column(Float)
    max_secondary: Mapped[float | None] = mapped_column(Float)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MedicationTime(Base):
    """Horario de toma (hora local del paciente). Antes: lista en medications.times."""

    __tablename__ = "medication_times"

    medication_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("medications.medication_id", ondelete="CASCADE"), primary_key=True
    )
    time_of_day: Mapped[time] = mapped_column(Time, primary_key=True)


class MedicationDay(Base):
    """Día de la semana en que aplica (0 = lunes ... 6 = domingo). Sin filas = todos los días."""

    __tablename__ = "medication_days"
    __table_args__ = (CheckConstraint("day_of_week BETWEEN 0 AND 6", name="day_of_week"),)

    medication_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("medications.medication_id", ondelete="CASCADE"), primary_key=True
    )
    day_of_week: Mapped[int] = mapped_column(SmallInteger, primary_key=True)


class Medication(Timestamps, Base):
    __tablename__ = "medications"
    __table_args__ = (
        CheckConstraint("grace_window_min BETWEEN 5 AND 240", name="grace_window_min"),
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="date_range"),
    )

    id: Mapped[uuid.UUID] = pk("medication_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    dose: Mapped[str] = mapped_column(String(60), nullable=False)  # cantidad y unidad: "50 mg"
    form: Mapped[str | None] = mapped_column(String(40))  # forma farmacéutica: comprimido, jarabe...
    instructions: Mapped[str | None] = mapped_column(Text)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date)
    grace_window_min: Mapped[int] = mapped_column(Integer, nullable=False, default=60, server_default="60")
    prescribed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    discontinued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    schedule_rows: Mapped[list[MedicationTime]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by=MedicationTime.time_of_day
    )
    day_rows: Mapped[list[MedicationDay]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by=MedicationDay.day_of_week
    )

    @property
    def times(self) -> list[str]:
        return [r.time_of_day.strftime("%H:%M") for r in sorted(self.schedule_rows, key=lambda r: r.time_of_day)]

    @times.setter
    def times(self, values: list[str]) -> None:
        parsed = sorted({time(int(v[:2]), int(v[3:5])) for v in values})
        sync_children(self.schedule_rows, parsed, lambda r: r.time_of_day, lambda t: MedicationTime(time_of_day=t))

    @property
    def days_of_week(self) -> list[int] | None:
        days = sorted(r.day_of_week for r in self.day_rows)
        return days or None

    @days_of_week.setter
    def days_of_week(self, values: list[int] | None) -> None:
        sync_children(self.day_rows, sorted(set(values or [])), lambda r: r.day_of_week, lambda d: MedicationDay(day_of_week=d))


class ScheduledDose(Base):
    """Dosis programada. El paciente se obtiene a través del medicamento (3FN)."""

    __tablename__ = "scheduled_doses"
    __table_args__ = (
        UniqueConstraint("medication_id", "scheduled_at"),
        Index("ix_scheduled_doses_status_scheduled", "status", "scheduled_at"),
        check_in("status", DOSE_STATUS),
        CheckConstraint("status <> 'missed' OR reason IS NOT NULL", name="missed_reason"),
    )

    id: Mapped[uuid.UUID] = pk("dose_id")
    medication_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("medications.medication_id", ondelete="CASCADE"), nullable=False
    )
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", server_default="pending")
    logged_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    logged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    postponed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Último recordatorio enviado a la hora de la toma (o de la toma pospuesta).
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Aviso a la cuidadora y la familia 5 min antes de la toma y 5 min después si sigue sin confirmar.
    pre_reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    late_reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
