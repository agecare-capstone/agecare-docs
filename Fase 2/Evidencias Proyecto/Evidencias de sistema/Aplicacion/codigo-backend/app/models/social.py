"""Asistente IA, chat, galería, contenido, tareas, cuidadora y marketplace (secciones 10 a 14)."""

import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, check_in, pk, sync_children
from app.models.domains import (
    ASSISTANT_SENDERS,
    CHAT_KINDS,
    CONTACT_CHANNELS,
    CONTENT_KINDS,
    DAILY_TASK_STATUS,
    PLANS,
    PRODUCT_CATEGORIES,
    REACTION_KINDS,
    SOURCE_KINDS,
    STORES,
    TASK_CATEGORIES,
    TASK_RECURRENCE,
    TASK_STATUS,
)

# ---------------------------------------------------------------------------
# Asistente IA
# ---------------------------------------------------------------------------


class AssistantConversation(Base):
    __tablename__ = "assistant_conversations"

    id: Mapped[uuid.UUID] = pk("conversation_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AssistantMessageSource(Base):
    """Dato del expediente que usó el asistente para responder (trazabilidad)."""

    __tablename__ = "assistant_message_sources"
    __table_args__ = (check_in("kind", SOURCE_KINDS),)

    id: Mapped[uuid.UUID] = pk("source_id")
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assistant_messages.message_id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(15), nullable=False)
    ref_id: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"
    __table_args__ = (check_in("sender", ASSISTANT_SENDERS),)

    id: Mapped[uuid.UUID] = pk("message_id")
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assistant_conversations.conversation_id", ondelete="CASCADE"), nullable=False, index=True
    )
    sender: Mapped[str] = mapped_column(String(10), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    source_rows: Mapped[list[AssistantMessageSource]] = relationship(cascade="all, delete-orphan", lazy="selectin")

    @property
    def sources(self) -> list[dict]:
        return [{"kind": s.kind, "id": s.ref_id, "label": s.label} for s in self.source_rows]

    @sources.setter
    def sources(self, values: list[dict]) -> None:
        self.source_rows = [
            AssistantMessageSource(kind=v["kind"], ref_id=str(v["id"])[:64], label=v["label"][:200]) for v in values or []
        ]


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("ix_chat_messages_patient_created", "patient_id", "created_at"),
        check_in("kind", CHAT_KINDS),
        CheckConstraint("duration_sec IS NULL OR duration_sec >= 0", name="duration_sec"),
    )

    id: Mapped[uuid.UUID] = pk("message_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False
    )
    sender_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )  # null = asistente
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    text: Mapped[str | None] = mapped_column(Text)
    upload_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("uploads.upload_id", ondelete="SET NULL")
    )
    duration_sec: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ChatReadPointer(Base):
    """Último mensaje leído por cada usuario en el chat de cada paciente."""

    __tablename__ = "chat_read_pointers"

    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True
    )
    last_read_message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chat_messages.message_id", ondelete="CASCADE"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ---------------------------------------------------------------------------
# Galería y contenido del adulto mayor
# ---------------------------------------------------------------------------


class Photo(Base):
    __tablename__ = "photos"

    id: Mapped[uuid.UUID] = pk("photo_id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False, index=True
    )
    upload_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("uploads.upload_id", ondelete="RESTRICT"), nullable=False
    )
    shared_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    caption: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PhotoReaction(Base):
    __tablename__ = "photo_reactions"
    __table_args__ = (
        Index("uq_photo_reactions_heart", "photo_id", "user_id", unique=True, postgresql_where=text("kind = 'heart'")),
        check_in("kind", REACTION_KINDS),
        CheckConstraint("kind <> 'voice' OR upload_id IS NOT NULL", name="voice_upload"),
    )

    id: Mapped[uuid.UUID] = pk("reaction_id")
    photo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("photos.photo_id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    upload_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("uploads.upload_id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ContentItem(Base):
    __tablename__ = "content_items"
    __table_args__ = (check_in("kind", CONTENT_KINDS),)

    id: Mapped[uuid.UUID] = pk("content_id")
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(String(200))
    audio_url: Mapped[str | None] = mapped_column(String(1024))
    locale: Mapped[str] = mapped_column(String(10), nullable=False, default="es")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


# ---------------------------------------------------------------------------
# Tareas de la cuidadora
# ---------------------------------------------------------------------------


class CareTask(Base):
    """Tarea diaria de la cuidadora (tabla daily_tasks, DAC05-203): única (un día) o diaria
    (desde start_date). status/completed_at/completed_by guardan el último estado marcado; el
    estado de cada día queda en care_task_completions, porque una tarea diaria se repite."""

    __tablename__ = "daily_tasks"
    __table_args__ = (
        check_in("category", TASK_CATEGORIES),
        check_in("recurrence", TASK_RECURRENCE),
        check_in("status", DAILY_TASK_STATUS),
        Index("ix_daily_tasks_patient_scheduled", "patient_id", "scheduled_time"),
    )

    id: Mapped[uuid.UUID] = pk("id")
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False, index=True
    )
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    time_of_day: Mapped[time | None] = mapped_column("scheduled_time", Time)  # hora local sugerida
    recurrence: Mapped[str] = mapped_column(String(10), nullable=False, default="once")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Último día (local) en que se avisó al adulto mayor 5 min antes de esta comida.
    reminder_sent_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending")
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )


class CareTaskCompletion(Base):
    """Estado de una tarea en un día concreto (sin fila = pendiente)."""

    __tablename__ = "care_task_completions"
    __table_args__ = (check_in("status", TASK_STATUS),)

    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("daily_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    task_date: Mapped[date] = mapped_column(Date, primary_key=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    done_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL")
    )
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CaregiverCheckin(Base):
    """Entrada (check-in) y salida (check-out) de turno de la cuidadora (DAC05-203).

    Un turno sin check_out_at está abierto; el índice único parcial impide tener dos
    turnos abiertos de la misma cuidadora con el mismo paciente."""

    __tablename__ = "caregiver_checkins"
    __table_args__ = (
        Index("ix_caregiver_checkins_caregiver_checkin", "caregiver_id", "check_in_at"),
        Index(
            "uq_caregiver_checkins_open",
            "caregiver_id",
            "patient_id",
            unique=True,
            postgresql_where=text("check_out_at IS NULL"),
        ),
        CheckConstraint("check_out_at IS NULL OR check_out_at >= check_in_at", name="order"),
    )

    id: Mapped[uuid.UUID] = pk("id")
    caregiver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False
    )
    check_in_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    check_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ---------------------------------------------------------------------------
# Perfil profesional, plan y marketplace
# ---------------------------------------------------------------------------


class CaregiverSpecialty(Base):
    __tablename__ = "caregiver_specialties"

    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("caregiver_profiles.profile_id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(80), primary_key=True)


class CaregiverLanguage(Base):
    __tablename__ = "caregiver_languages"

    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("caregiver_profiles.profile_id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(40), primary_key=True)


class CaregiverZone(Base):
    __tablename__ = "caregiver_zones"

    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("caregiver_profiles.profile_id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(80), primary_key=True)


class CaregiverCertification(Base):
    __tablename__ = "caregiver_certifications"
    __table_args__ = (CheckConstraint("year IS NULL OR year BETWEEN 1950 AND 2100", name="year"),)

    id: Mapped[uuid.UUID] = pk("certification_id")
    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("caregiver_profiles.profile_id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    issuer: Mapped[str | None] = mapped_column(String(150))
    year: Mapped[int | None] = mapped_column(SmallInteger)
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.document_id", ondelete="SET NULL")
    )


def _names(rows) -> list[str]:
    return sorted(r.name for r in rows)


class CaregiverProfile(Timestamps, Base):
    """Perfil profesional. La calificación y el número de reseñas se calculan desde caregiver_reviews."""

    __tablename__ = "caregiver_profiles"
    __table_args__ = (
        check_in("contact_channel", CONTACT_CHANNELS),
        CheckConstraint("years_experience IS NULL OR years_experience BETWEEN 0 AND 70", name="years_experience"),
    )

    id: Mapped[uuid.UUID] = pk("profile_id")
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), unique=True, nullable=False
    )
    headline: Mapped[str | None] = mapped_column(String(150))
    bio: Mapped[str | None] = mapped_column(Text)
    years_experience: Mapped[int | None] = mapped_column(Integer)
    contact_channel: Mapped[str] = mapped_column(String(10), nullable=False, default="phone")
    contact_value: Mapped[str | None] = mapped_column(String(254))
    is_listed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_featured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    specialty_rows: Mapped[list[CaregiverSpecialty]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    language_rows: Mapped[list[CaregiverLanguage]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    zone_rows: Mapped[list[CaregiverZone]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    certification_rows: Mapped[list[CaregiverCertification]] = relationship(cascade="all, delete-orphan", lazy="selectin")

    @property
    def specialties(self) -> list[str]:
        return _names(self.specialty_rows)

    @specialties.setter
    def specialties(self, values: list[str]) -> None:
        sync_children(self.specialty_rows, [v.strip() for v in values or [] if v.strip()], lambda r: r.name, lambda v: CaregiverSpecialty(name=v))

    @property
    def languages(self) -> list[str]:
        return _names(self.language_rows)

    @languages.setter
    def languages(self, values: list[str]) -> None:
        sync_children(self.language_rows, [v.strip() for v in values or [] if v.strip()], lambda r: r.name, lambda v: CaregiverLanguage(name=v))

    @property
    def zones(self) -> list[str]:
        return _names(self.zone_rows)

    @zones.setter
    def zones(self, values: list[str]) -> None:
        sync_children(self.zone_rows, [v.strip() for v in values or [] if v.strip()], lambda r: r.name, lambda v: CaregiverZone(name=v))

    @property
    def certifications(self) -> list[dict]:
        return [
            {"name": c.name, "issuer": c.issuer, "year": c.year, "document_id": str(c.document_id) if c.document_id else None}
            for c in self.certification_rows
        ]

    @certifications.setter
    def certifications(self, values: list[dict]) -> None:
        self.certification_rows = [
            CaregiverCertification(name=v["name"], issuer=v.get("issuer"), year=v.get("year"), document_id=v.get("document_id"))
            for v in values or []
        ]


class CaregiverSubscription(Base):
    __tablename__ = "caregiver_subscriptions"
    __table_args__ = (check_in("plan", PLANS), check_in("store", STORES))

    id: Mapped[uuid.UUID] = pk("subscription_id")
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), unique=True, nullable=False
    )
    plan: Mapped[str] = mapped_column(String(10), nullable=False, default="free")
    store: Mapped[str | None] = mapped_column(String(15))
    purchase_token: Mapped[str | None] = mapped_column(String(1024))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JobOffer(Base):
    __tablename__ = "job_offers"

    id: Mapped[uuid.UUID] = pk("job_id")
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    zone: Mapped[str] = mapped_column(String(100), nullable=False)
    schedule: Mapped[str] = mapped_column(String(150), nullable=False)
    pay_range: Mapped[str | None] = mapped_column(String(100))
    contact_info: Mapped[str] = mapped_column(String(254), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductPhoto(Base):
    __tablename__ = "product_photos"
    __table_args__ = (CheckConstraint("position >= 0", name="position"),)

    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("marketplace_products.product_id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)


class MarketplaceProduct(Base):
    __tablename__ = "marketplace_products"
    __table_args__ = (check_in("category", PRODUCT_CATEGORIES),)

    id: Mapped[uuid.UUID] = pk("product_id")
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[str] = mapped_column(String(20), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    price_range: Mapped[str] = mapped_column(String(60), nullable=False)
    external_url: Mapped[str | None] = mapped_column(String(1024))
    contact_info: Mapped[str | None] = mapped_column(String(254))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    photo_rows: Mapped[list[ProductPhoto]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by=ProductPhoto.position
    )

    @property
    def photos(self) -> list[str]:
        return [p.url for p in self.photo_rows]

    @photos.setter
    def photos(self, values: list[str]) -> None:
        self.photo_rows = [ProductPhoto(position=i, url=u) for i, u in enumerate(values or [])]


class CaregiverReview(Base):
    __tablename__ = "caregiver_reviews"
    __table_args__ = (
        UniqueConstraint("profile_id", "author_id"),
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating"),
    )

    id: Mapped[uuid.UUID] = pk("review_id")
    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("caregiver_profiles.profile_id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ContactRequest(Base):
    __tablename__ = "contact_requests"

    id: Mapped[uuid.UUID] = pk("contact_request_id")
    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("caregiver_profiles.profile_id", ondelete="CASCADE"), nullable=False
    )
    family_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
