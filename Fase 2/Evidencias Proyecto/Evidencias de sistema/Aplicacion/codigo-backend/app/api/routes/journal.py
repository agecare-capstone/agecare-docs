"""Sección 7 — Observaciones, incidentes, notas de relevo y check-in."""

import re
import unicodedata
import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import case, func, literal, select, union_all

from app.api.deps import CAREGIVER, ELDER, FAMILY, CurrentUser, DbSession, load_member, page_params
from app.core.errors import ApiError
from app.core.timeutil import dt, local_day_bounds, local_today, now_utc, uid
from app.models import ElderCheckin, HandoverNote, Incident, Observation, PatientMember, Upload, User
from app.services import checkins as shifts
from app.services import push, storage
from app.services.alerts import create_alert
from app.services.family import notify_family, notify_shift

router = APIRouter(tags=["Bitácora del expediente"])

Category = Literal["mood", "appetite", "sleep", "hygiene", "activity", "incident_note", "skin", "general"]
Severity = Literal["low", "medium", "high"]
# Nombre en español de cada categoría (la app muestra este texto).
CATEGORY_LABELS = {
    "mood": "Estado de ánimo",
    "appetite": "Alimentación",
    "sleep": "Sueño",
    "hygiene": "Higiene",
    "activity": "Movilidad",
    "incident_note": "Incidente",
    "skin": "Lesión/Piel",
    "general": "General",
}
# La app envía el nombre en español; se traduce al código del contrato.
CATEGORY_ALIASES = {
    "alimentacion": "appetite",
    "animo": "mood",
    "estado de animo": "mood",
    "sueno": "sleep",
    "movilidad": "activity",
    "actividad": "activity",
    "higiene": "hygiene",
    "lesion/piel": "skin",
    "lesion": "skin",
    "piel": "skin",
    "incidente": "incident_note",
    "general": "general",
    "otro": "general",
}
SEVERITY_ALIASES = {"baja": "low", "media": "medium", "alta": "high"}
UUID_IN_PATH = re.compile(r"/([0-9a-fA-F-]{36})/[^/?]+(?:\?|$)")
FEELING_TEXT = {"good": "Me siento bien hoy.", "regular": "Me siento regular hoy.", "bad": "Me siento mal hoy."}
ELDER_CHECKIN_TITLES = {
    "good": "Hoy se siente bien",
    "regular": "Hoy se siente regular",
    "bad": "Hoy se siente mal",
}
INCIDENT_TYPE_LABELS = {"fall": "Caída", "pain": "Dolor", "confusion": "Confusión", "wandering": "Deambulación", "other": "Otro"}
INCIDENT_SEVERITY_LABELS = {"low": "leve", "medium": "moderado", "critical": "crítico"}


def _plain(value: str) -> str:
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return " ".join(text.lower().split())


class ObservationIn(BaseModel):
    category: Category = "general"
    severity: Severity | None = None
    text: str = Field(min_length=1, max_length=2000)
    photo_upload_id: uuid.UUID | None = None
    # Compatibilidad con la app actual: envía la URL devuelta al subir la foto.
    media_url: str | None = Field(default=None, max_length=2000)

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, value):
        if value is None:
            return "general"
        if isinstance(value, str) and value not in CATEGORY_LABELS:
            return CATEGORY_ALIASES.get(_plain(value), value)
        return value

    @field_validator("severity", mode="before")
    @classmethod
    def _severity(cls, value):
        return SEVERITY_ALIASES.get(_plain(value), value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _media(self):
        if self.photo_upload_id is None and self.media_url:
            match = UUID_IN_PATH.search(self.media_url)
            if match is None:
                raise ValueError("media_url no corresponde a un archivo subido")
            self.photo_upload_id = uuid.UUID(match.group(1))
        return self


# La app envía el tipo con su nombre en español; se traduce al código del contrato. Si el
# tipo no tiene código propio, el nombre queda al inicio de la descripción para no perderlo.
INCIDENT_TYPE_ALIASES: dict[str, tuple[str, str | None]] = {
    "caida": ("fall", None),
    "fuga / desorientacion": ("wandering", None),
    "fuga": ("wandering", None),
    "desorientacion": ("confusion", None),
    "confusion": ("confusion", None),
    "dolor": ("pain", None),
    "golpe o lesion": ("pain", "Golpe o lesión"),
    "reaccion adversa": ("other", "Reacción adversa"),
    "emergencia medica": ("other", "Emergencia médica"),
    "otro": ("other", None),
}
# "Grave" en la app (high) es crítico: genera alerta a la familia.
INCIDENT_SEVERITY_ALIASES = {
    "high": "critical",
    "grave": "critical",
    "alta": "critical",
    "moderada": "medium",
    "media": "medium",
    "leve": "low",
    "baja": "low",
}


class IncidentIn(BaseModel):
    type: Literal["fall", "pain", "confusion", "wandering", "other"]
    severity: Literal["low", "medium", "critical"]
    occurred_at: datetime | None = None
    description: str = Field(min_length=1, max_length=2000)
    photo_upload_id: uuid.UUID | None = None
    # Compatibilidad con la app actual: envía la URL devuelta al subir la foto.
    media_url: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="before")
    @classmethod
    def _app_values(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        raw_type = data.get("type")
        if isinstance(raw_type, str) and raw_type not in INCIDENT_TYPE_LABELS:
            code, label = INCIDENT_TYPE_ALIASES.get(_plain(raw_type), (raw_type, None))
            data["type"] = code
            description = data.get("description")
            if label and isinstance(description, str) and description.strip():
                data["description"] = f"{label}: {description.strip()}"
        raw_severity = data.get("severity")
        if isinstance(raw_severity, str):
            data["severity"] = INCIDENT_SEVERITY_ALIASES.get(_plain(raw_severity), raw_severity)
        return data

    @model_validator(mode="after")
    def _media(self):
        if self.photo_upload_id is None and self.media_url:
            match = UUID_IN_PATH.search(self.media_url)
            if match is None:
                raise ValueError("media_url no corresponde a un archivo subido")
            self.photo_upload_id = uuid.UUID(match.group(1))
        return self


class HandoverIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class CheckinIn(BaseModel):
    feeling: Literal["good", "regular", "bad"] | None = None
    # Compatibilidad con la app actual: inicio/fin de turno de la cuidadora.
    type: Literal["in", "out"] | None = None
    lat: float | None = None
    lng: float | None = None

    @model_validator(mode="after")
    def _one(self):
        if self.feeling is None and self.type is None:
            raise ValueError("Debes indicar feeling")
        return self


async def _check_upload(session, upload_id: uuid.UUID | None, user: User) -> None:
    if upload_id is None:
        return
    upload = await session.get(Upload, upload_id)
    if upload is None or upload.user_id != user.id:
        raise ApiError(400, "UPLOAD_NOT_FOUND", "El archivo referenciado no existe o no se completó la subida.")


async def _check_observation_photo(session, upload_id: uuid.UUID | None, user: User) -> None:
    """La foto de una observación debe ser JPEG, PNG o WebP de 5 MB como máximo (DAC05-207)."""
    await _check_upload(session, upload_id, user)
    if upload_id is None:
        return
    upload = await session.get(Upload, upload_id)
    if upload.content_type not in storage.ALLOWED_TYPES["observation_photo"]:
        raise ApiError(400, "UNSUPPORTED_FILE_TYPE", "La foto debe ser JPEG, PNG o WebP.")
    if upload.size_bytes > storage.OBSERVATION_MAX_BYTES:
        raise ApiError(400, "FILE_TOO_LARGE", "La foto no puede pesar más de 5 MB.")


async def _photo_url(session, upload_id: uuid.UUID | None) -> str | None:
    if upload_id is None:
        return None
    upload = await session.get(Upload, upload_id)
    return storage.download_url(upload.blob_path, storage.OBSERVATION_MAX_TTL) if upload else None


async def _notify_family(session, patient_id: uuid.UUID, author: User, obs: Observation) -> None:
    """Avisa a la familia de la observación nueva (DAC05-22), según sus preferencias."""
    family = (
        await session.scalars(
            select(PatientMember.user_id).where(
                PatientMember.patient_id == patient_id,
                PatientMember.role == FAMILY,
                PatientMember.user_id != author.id,
            )
        )
    ).all()
    label = CATEGORY_LABELS.get(obs.category, obs.category)
    urgent = " (gravedad alta)" if obs.severity == "high" else ""
    await push.send_to_users(
        session,
        list(family),
        title=f"Nueva observación{urgent}: {label}",
        body=f"{author.full_name}: {obs.text[:150]}",
        data={"type": "observation", "observation_id": str(obs.id), "patient_id": str(patient_id)},
    )


async def _author(session, user_id: uuid.UUID | None, patient_id: uuid.UUID) -> dict | None:
    if user_id is None:
        return None
    row = (
        await session.execute(
            select(User.full_name, PatientMember.role)
            .join(PatientMember, (PatientMember.user_id == User.id) & (PatientMember.patient_id == patient_id), isouter=True)
            .where(User.id == user_id)
        )
    ).first()
    if row is None:
        return None
    return {"user_id": uid(user_id), "full_name": row[0], "role": row[1]}


@router.post("/patients/{patient_id}/observations", status_code=201, summary="Registrar observación")
async def create_observation(patient_id: uuid.UUID, body: ObservationIn, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id, {CAREGIVER}, demo_family=True)
    await _check_observation_photo(session, body.photo_upload_id, user)
    obs = Observation(
        patient_id=patient_id,
        author_id=user.id,
        category=body.category,
        severity=body.severity,
        text=body.text,
        photo_upload_id=body.photo_upload_id, created_at=now_utc(),
    )
    session.add(obs)
    await session.flush()
    await _notify_family(session, patient_id, user, obs)
    return {
        "observation_id": uid(obs.id),
        "created_at": dt(obs.created_at),
        # Compatibilidad con la app actual
        "id": uid(obs.id),
        "category": obs.category,
        "category_label": CATEGORY_LABELS.get(obs.category, obs.category),
        "severity": obs.severity,
        "text": obs.text,
        "photo_url": await _photo_url(session, obs.photo_upload_id),
        "author": await _author(session, user.id, patient_id),
    }


@router.get("/patients/{patient_id}/observations", summary="Consultar bitácora de observaciones")
async def list_observations(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    request: Request,
    category: Category | None = None,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    page: int = 1,
    page_size: int = 20,
) -> dict:
    patient, _ = await load_member(session, user, patient_id, request=request)
    page, page_size, offset = page_params(page, page_size)
    start = local_day_bounds(date_from.date(), patient.timezone)[0] if date_from else None
    end = local_day_bounds(date_to.date(), patient.timezone)[1] if date_to else None

    # La bitácora une las observaciones de la cuidadora con los check-in del adulto mayor
    # (sección 7.6), leídos de su propia tabla para no duplicar el dato como texto.
    obs_filters = [Observation.patient_id == patient_id, Observation.deleted_at.is_(None)]
    if category:
        obs_filters.append(Observation.category == category)
    if start:
        obs_filters.append(Observation.created_at >= start)
    if end:
        obs_filters.append(Observation.created_at <= end)
    feeling_text = case(*[(ElderCheckin.feeling == k, v) for k, v in FEELING_TEXT.items()])
    observations = select(
        Observation.id.label("entry_id"), Observation.category.label("category"), Observation.text.label("text"),
        Observation.author_id.label("author_id"), Observation.created_at.label("created_at"),
        Observation.photo_upload_id.label("photo_upload_id"), Observation.severity.label("severity"),
    ).where(*obs_filters)
    queries = [observations]
    if category in (None, "mood"):
        ck_filters = [ElderCheckin.patient_id == patient_id]
        if start:
            ck_filters.append(ElderCheckin.created_at >= start)
        if end:
            ck_filters.append(ElderCheckin.created_at <= end)
        queries.append(
            select(
                ElderCheckin.id, literal("mood"), feeling_text, ElderCheckin.user_id, ElderCheckin.created_at,
                literal(None, type_=Observation.photo_upload_id.type),
                literal(None, type_=Observation.severity.type),
            ).where(*ck_filters)
        )
    entries = union_all(*queries).subquery()
    total = await session.scalar(select(func.count()).select_from(entries))
    rows = await session.execute(
        select(entries).order_by(entries.c.created_at.desc()).offset(offset).limit(page_size)
    )
    rows = rows.all()
    # Foto de cada observación con un enlace de lectura temporal (60 min como máximo, DAC05-208).
    upload_ids = {r[5] for r in rows if r[5] is not None}
    blobs = (
        dict((await session.execute(select(Upload.id, Upload.blob_path).where(Upload.id.in_(upload_ids)))).all())
        if upload_ids
        else {}
    )
    items = []
    for entry_id, cat, txt, author_id, created_at, photo_id, severity in rows:
        blob = blobs.get(photo_id)
        items.append(
            {
                "observation_id": uid(entry_id),
                "category": cat,
                "category_label": CATEGORY_LABELS.get(cat, cat),
                "severity": severity,
                "text": txt,
                "photo_url": storage.download_url(blob, storage.OBSERVATION_MAX_TTL) if blob else None,
                "author": await _author(session, author_id, patient_id),
                "created_at": dt(created_at),
                "id": uid(entry_id),
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/patients/{patient_id}/incidents", status_code=201, summary="Registrar incidente")
async def create_incident(patient_id: uuid.UUID, body: IncidentIn, user: CurrentUser, session: DbSession) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER}, demo_family=True)
    await _check_upload(session, body.photo_upload_id, user)
    occurred = body.occurred_at or now_utc()
    incident = Incident(
        patient_id=patient_id, author_id=user.id, type=body.type, severity=body.severity,
        occurred_at=occurred, description=body.description, photo_upload_id=body.photo_upload_id,
        created_at=now_utc(),
    )
    session.add(incident)
    await session.flush()
    triggered = False
    if body.severity == "critical":
        alert = await create_alert(
            session,
            patient_id=patient_id,
            type="fall" if body.type == "fall" else "sos",
            severity="critical",
            title=("Caída registrada" if body.type == "fall" else "Incidente crítico") + f": {patient.full_name}",
            detail=body.description,
            payload={"incident_id": str(incident.id), "incident_type": body.type, "occurred_at": dt(occurred)},
            dedupe_key=f"incident:{incident.id}",
        )
        if alert is not None:
            incident.alert_id = alert.id
            triggered = True
    else:
        # Los incidentes leves o moderados no son alerta, pero la familia igual se entera.
        await notify_family(
            session, patient, user,
            kind="incident",
            title=f"Incidente {INCIDENT_SEVERITY_LABELS[body.severity]}",
            detail=f"{INCIDENT_TYPE_LABELS[body.type]}. {body.description}",
            data={"incident_id": incident.id},
        )
    return {"incident_id": uid(incident.id), "alert_triggered": triggered}


@router.post("/patients/{patient_id}/handover-notes", status_code=201, summary="Nota de relevo entre turnos")
async def create_handover(patient_id: uuid.UUID, body: HandoverIn, user: CurrentUser, session: DbSession) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER}, demo_family=True)
    note = HandoverNote(patient_id=patient_id, author_id=user.id, text=body.text, created_at=now_utc())
    session.add(note)
    await session.flush()
    await notify_family(
        session, patient, user, kind="handover", title="Nota de relevo", detail=note.text,
        data={"note_id": note.id},
    )
    return {
        "note_id": uid(note.id),
        "created_at": dt(note.created_at),
        "id": uid(note.id),
        "text": note.text,
        "author": await _author(session, user.id, patient_id),
    }


@router.get("/patients/{patient_id}/handover-notes", summary="Consultar notas de relevo")
async def list_handover(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, limit: int = 10) -> dict:
    await load_member(session, user, patient_id, {CAREGIVER, FAMILY})
    limit = max(1, min(limit, 100))
    rows = await session.scalars(
        select(HandoverNote)
        .where(HandoverNote.patient_id == patient_id, HandoverNote.created_at >= now_utc() - timedelta(hours=72))
        .order_by(HandoverNote.created_at.desc())
        .limit(limit)
    )
    items = []
    for n in rows.all():
        items.append(
            {
                "note_id": uid(n.id),
                "text": n.text,
                "author": await _author(session, n.author_id, patient_id),
                "created_at": dt(n.created_at),
                "id": uid(n.id),
            }
        )
    return {"items": items}


@router.post("/patients/{patient_id}/checkin", status_code=201, summary="Check-in del adulto mayor")
async def checkin(patient_id: uuid.UUID, body: CheckinIn, user: CurrentUser, session: DbSession) -> dict:
    if body.feeling is None:
        # Inicio/fin de turno de la cuidadora (app actual): queda en la bitácora.
        patient, _ = await load_member(session, user, patient_id, {CAREGIVER})
        # El turno queda en caregiver_checkins (DAC05-203) y además en la bitácora.
        current = await shifts.open_checkin(session, user.id, patient_id)
        changed = False
        if body.type == "in" and current is None:
            current = await shifts.start_shift(session, user.id, patient_id)
            changed = True
        elif body.type == "out" and current is not None:
            shifts.end_shift(current)
            changed = True
        text = "Inicio de turno." if body.type == "in" else "Fin de turno."
        session.add(Observation(patient_id=patient_id, author_id=user.id, category="general", text=text, created_at=now_utc()))
        if changed:
            # Un doble toque en "Iniciar turno" no repite el aviso.
            await notify_shift(session, patient, user, starting=body.type == "in")
        return {
            "shift_status": "checked_in" if body.type == "in" else "checked_out",
            "checkin": shifts.checkin_out(current) if current else None,
        }

    patient, _ = await load_member(session, user, patient_id, {ELDER})
    today = local_today(patient.timezone)
    existing = await session.scalar(
        select(ElderCheckin).where(ElderCheckin.patient_id == patient_id, ElderCheckin.checkin_date == today)
    )
    before = existing.feeling if existing is not None else None
    if existing is None:
        existing = ElderCheckin(patient_id=patient_id, checkin_date=today, feeling=body.feeling, created_at=now_utc())
        session.add(existing)
    existing.user_id = user.id
    existing.feeling = body.feeling
    existing.created_at = now_utc()
    await session.flush()
    if body.feeling != before:
        # Solo a la familia; si cambia de opinión en el día, se avisa el nuevo estado.
        await notify_family(
            session, patient, user,
            kind="elder_checkin",
            title=ELDER_CHECKIN_TITLES[body.feeling],
            detail=FEELING_TEXT[body.feeling],
            data={"checkin_id": existing.id, "feeling": body.feeling},
        )
    return {"checkin_id": uid(existing.id), "date": today.isoformat()}
