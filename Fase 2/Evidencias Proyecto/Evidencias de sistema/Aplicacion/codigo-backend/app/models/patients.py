"""Pacientes, padecimientos, círculo de cuidado, invitaciones y wearables (sección 4)."""

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, check_in, pk, sync_children
from app.models.domains import ROLES, SEX


class PatientCondition(Base):
    """Padecimientos relevantes del paciente (antes una lista en patients.conditions)."""

    __tablename__ = "patient_conditions"
    __table_args__ = (UniqueConstraint("patient_id", "name"),)

    id: Mapped[uuid.UUID] = pk("condition_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)


class Patient(Timestamps, Base):
    __tablename__ = "patients"
    __table_args__ = (check_in("sex", SEX),)

    id: Mapped[uuid.UUID] = pk("patient_id")
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    birth_date: Mapped[date] = mapped_column(Date, nullable=False)
    sex: Mapped[str | None] = mapped_column(String(10))
    photo_url: Mapped[str | None] = mapped_column(String(1024))
    notes: Mapped[str | None] = mapped_column(Text)
    # Domicilio: se muestra en la pantalla de emergencia ante una caída (DAC05-84).
    address: Mapped[str | None] = mapped_column(String(255))
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="America/Santiago", server_default="America/Santiago"
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    condition_rows: Mapped[list[PatientCondition]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by=PatientCondition.name
    )

    @property
    def conditions(self) -> list[str]:
        return sorted(c.name for c in self.condition_rows)

    @conditions.setter
    def conditions(self, values: list[str]) -> None:
        cleaned = [v.strip() for v in values or [] if v and v.strip()]
        sync_children(self.condition_rows, cleaned, lambda c: c.name, lambda v: PatientCondition(name=v))


class PatientMember(Base):
    __tablename__ = "patient_members"
    __table_args__ = (UniqueConstraint("patient_id", "user_id"), check_in("role", ROLES))

    id: Mapped[uuid.UUID] = pk("member_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    is_owner: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = (check_in("role", ROLES), CheckConstraint("code ~ '^[0-9]{6}$'", name="code"))

    id: Mapped[uuid.UUID] = pk("invitation_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False, index=True
    )
    email: Mapped[str | None] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    # Código numérico de 6 dígitos para compartir verbalmente (usado por la app).
    code: Mapped[str] = mapped_column(String(6), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Wearable(Base):
    __tablename__ = "wearables"
    __table_args__ = (CheckConstraint("battery_pct BETWEEN 0 AND 100", name="battery_pct"),)

    id: Mapped[uuid.UUID] = pk("wearable_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False, index=True
    )
    serial_number: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    # Estado reportado por el dispositivo en la última sincronización.
    battery_pct: Mapped[int | None] = mapped_column(Integer)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
