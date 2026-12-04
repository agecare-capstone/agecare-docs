"""Sección 9 — Alertas y notificaciones (pilar central)."""

import hmac
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.deps import (
    CAREGIVER,
    DOCTOR,
    ELDER,
    FAMILY,
    CurrentUser,
    DbSession,
    _bearer,
    get_current_user,
    load_member,
    page_params,
)
from app.core.config import get_settings
from app.core.errors import ApiError, not_found, unauthorized
from app.core.timeutil import dt, now_utc, uid
from app.db.session import SessionLocal
from app.models import Alert, Patient, PatientMember, SosEvent, User
from app.services import push
from app.services.alerts import alert_out, create_alert, notify_alert, patient_names

router = APIRouter(tags=["Alertas y notificaciones"])
log = logging.getLogger("agecare.alerts")


class ResolveIn(BaseModel):
    resolution_note: str | None = Field(default=None, max_length=1000)
    note: str | None = Field(default=None, max_length=1000, description="Alias usado por la app actual")
    false_alarm: bool = Field(default=False, description="Descartar como falsa alarma; exige justificación en la nota")


class SosIn(BaseModel):
    note: str | None = Field(default=None, max_length=1000)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)


@router.get("/users/me/alerts", summary="Centro de alertas (todas)")
async def list_alerts(
    user: CurrentUser,
    session: DbSession,
    status: Literal["active", "acknowledged", "resolved", "all"] = "active",
    patient_id: uuid.UUID | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    page, page_size, offset = page_params(page, page_size)
    patient_ids = select(PatientMember.patient_id).where(PatientMember.user_id == user.id)
    filters = [Alert.patient_id.in_(patient_ids)]
    if patient_id:
        filters.append(Alert.patient_id == patient_id)
    base = list(filters)
    if status != "all":
        filters.append(Alert.status == status)
    total = await session.scalar(select(func.count()).select_from(Alert).where(*filters))
    unread = await session.scalar(select(func.count()).select_from(Alert).where(*base, Alert.status == "active"))
    rows = (
        await session.scalars(
            select(Alert).where(*filters).order_by(Alert.created_at.desc()).offset(offset).limit(page_size)
        )
    ).all()
    names = await patient_names(session, {a.patient_id for a in rows})
    return {
        "items": [alert_out(a, names.get(a.patient_id, "")) for a in rows],
        "total": total,
        "unread_count": unread,
        "page": page,
        "page_size": page_size,
    }


async def _alert_for(session, alert_id: uuid.UUID, user: User) -> Alert:
    alert = await session.get(Alert, alert_id)
    if alert is None:
        raise not_found()
    # El médico también puede dar por vista o resuelta una alerta (feedback del equipo).
    await load_member(session, user, alert.patient_id, {FAMILY, CAREGIVER, DOCTOR})
    return alert


@router.post("/alerts/{alert_id}/acknowledge", summary="Marcar alerta como atendida")
async def acknowledge(alert_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    alert = await _alert_for(session, alert_id, user)
    if alert.status != "active":
        raise ApiError(409, "ALERT_ALREADY_CLOSED", "La alerta ya fue atendida o resuelta.")
    alert.status = "acknowledged"
    alert.acknowledged_by = user.id
    alert.acknowledged_at = now_utc()
    return {"alert_id": uid(alert.id), "status": alert.status}


@router.post("/alerts/{alert_id}/resolve", summary="Resolver alerta")
async def resolve(alert_id: uuid.UUID, user: CurrentUser, session: DbSession, body: ResolveIn | None = None) -> dict:
    alert = await _alert_for(session, alert_id, user)
    if alert.status == "resolved":
        raise ApiError(409, "ALERT_ALREADY_CLOSED", "La alerta ya fue atendida o resuelta.")
    note = (body.resolution_note or body.note) if body else None
    false_alarm = bool(body and body.false_alarm)
    if false_alarm and not (note and note.strip()):
        raise ApiError(422, "VALIDATION_ERROR", "Hay datos inválidos en la solicitud. Revisa los campos marcados.",
                       [{"field": "note", "message": "Explica por qué es una falsa alarma", "type": "missing"}])
    if alert.acknowledged_by is None:
        alert.acknowledged_by = user.id
        alert.acknowledged_at = now_utc()
    alert.status = "resolved"
    alert.resolved_by = user.id
    alert.resolved_at = now_utc()
    alert.resolution_note = note
    alert.is_false_alarm = false_alarm

    # AGE-505: quienes recibieron la alerta (familia y cuidadoras, igual que
    # notify_alert) se enteran de que ya se atendió, según sus preferencias.
    others = (
        await session.scalars(
            select(PatientMember.user_id).where(
                PatientMember.patient_id == alert.patient_id,
                PatientMember.role.in_([FAMILY, CAREGIVER]),
                PatientMember.user_id != user.id,
            )
        )
    ).all()
    body = f"{user.full_name}: {note}" if note else f"{user.full_name} marcó la alerta como atendida."
    title = f"Falsa alarma: {alert.title}" if false_alarm else f"Atendida: {alert.title}"
    await push.send_to_users(
        session, list(others), title=title, body=body[:200],
        data={"type": "alert_resolved", "alert_id": str(alert.id), "patient_id": str(alert.patient_id)},
        alert_type=alert.type,
    )
    return {"alert_id": uid(alert.id), "status": alert.status}


@router.post("/patients/{patient_id}/sos", status_code=201, summary="Disparar SOS")
async def trigger_sos(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, body: SosIn | None = None) -> dict:
    body = body or SosIn()
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, ELDER}, demo_family=True)
    detail = f"{user.full_name} activó el botón SOS."
    if body.note:
        detail += f" {body.note}"
    alert = await create_alert(
        session,
        patient_id=patient_id,
        type="sos",
        severity="critical",
        title=f"SOS: {patient.full_name}",
        detail=detail,
        payload={"triggered_by": str(user.id), "lat": body.lat, "lng": body.lng, "note": body.note},
        notify=False,
    )
    session.add(
        SosEvent(
            patient_id=patient_id, triggered_by=user.id, note=body.note, lat=body.lat, lng=body.lng,
            alert_id=alert.id, created_at=now_utc(),
        )
    )
    notified = await notify_alert(session, alert)
    contacts = await session.execute(
        select(User.full_name, User.phone, PatientMember.role)
        .join(PatientMember, PatientMember.user_id == User.id)
        .where(PatientMember.patient_id == patient_id, PatientMember.role.in_([FAMILY, DOCTOR]), User.id != user.id)
    )
    return {
        "alert_id": uid(alert.id),
        "notified_count": notified,
        "emergency_contacts": [{"full_name": n, "phone": p, "role": r} for n, p, r in contacts.all()],
    }


class TelemetryIn(BaseModel):
    """Datos del reloj al momento del evento. Acepta campos extra según el fabricante."""

    model_config = ConfigDict(extra="allow")

    accelerometer: dict[str, float] | None = Field(default=None, description="Ejes x, y, z en m/s².")
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)


class CriticalEventIn(BaseModel):
    patient_id: uuid.UUID
    event_type: Literal["fall_detected", "sos_manual"]
    timestamp: datetime = Field(description="Momento del evento (ISO-8601).")
    confidence_level: float = Field(ge=0.0, le=1.0, description="Confianza de la detección, de 0.0 a 1.0.")
    telemetry_snapshot: TelemetryIn | None = None


async def _notify_in_background(alert_id: uuid.UUID) -> None:
    """Push fuera de la solicitud: la respuesta no espera a FCM (DAC05-192)."""
    try:
        async with SessionLocal() as session:
            alert = await session.get(Alert, alert_id)
            if alert is not None:
                await notify_alert(session, alert)
                await session.commit()
    except Exception:
        log.exception("No se pudo notificar la alerta crítica %s", alert_id)


@router.post(
    "/alerts/critical-event",
    status_code=201,
    summary="Evento crítico del wearable (caída o SOS)",
    description="Recibe una caída detectada o un SOS del reloj y crea una alerta crítica. La notificación push "
    "se envía en segundo plano, así la respuesta es inmediata. Se autentica con la clave del dispositivo "
    "(cabecera X-Device-Key) o con el token Bearer de un miembro del círculo de cuidado. Si el reloj reenvía "
    "el mismo evento, no se duplica la alerta.",
    responses={
        201: {
            "content": {
                "application/json": {
                    "example": {"alert_id": "0b7e6f1e-0000-4000-8000-000000000003", "status": "active", "duplicate": False}
                }
            }
        },
        401: {"description": "Sin token Bearer válido ni clave de dispositivo."},
        403: {"description": "El usuario no pertenece al círculo de cuidado del paciente."},
        404: {"description": "El paciente no existe."},
    },
)
async def critical_event(
    body: CriticalEventIn,
    session: DbSession,
    background: BackgroundTasks,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    x_device_key: Annotated[str | None, Header(description="Clave del dispositivo (DEVICE_API_KEY).")] = None,
) -> dict:
    if x_device_key is not None:
        expected = get_settings().device_api_key
        if not expected or not hmac.compare_digest(x_device_key, expected):
            raise unauthorized()
        patient = await session.get(Patient, body.patient_id)
        if patient is None or patient.deleted_at is not None:
            raise not_found()
        source = "device"
    else:
        user = await get_current_user(session, creds)
        patient, _ = await load_member(session, user, body.patient_id)
        source = "app"

    measured_at = body.timestamp if body.timestamp.tzinfo else body.timestamp.replace(tzinfo=UTC)
    telemetry = body.telemetry_snapshot.model_dump(exclude_none=True) if body.telemetry_snapshot else {}
    is_fall = body.event_type == "fall_detected"
    confidence = round(body.confidence_level * 100)
    alert = await create_alert(
        session,
        patient_id=patient.id,
        type="fall" if is_fall else "sos",
        severity="critical",
        title=f"Posible caída de {patient.full_name}" if is_fall else f"SOS: {patient.full_name}",
        detail=(
            f"El wearable detectó una posible caída (confianza {confidence}%). Comunícate de inmediato."
            if is_fall
            else f"{patient.full_name} activó el SOS desde el reloj."
        ),
        payload={
            "source": source,
            "event_type": body.event_type,
            "measured_at": dt(measured_at),
            "confidence_level": body.confidence_level,
            "telemetry": telemetry,
            # La pantalla de acción inmediata muestra la última ubicación conocida.
            "lat": telemetry.get("lat"),
            "lng": telemetry.get("lng"),
        },
        dedupe_key=f"critical:{patient.id}:{body.event_type}:{measured_at.isoformat()}",
        notify=False,
    )
    duplicate = alert is None
    if duplicate:
        alert = await session.scalar(
            select(Alert).where(Alert.dedupe_key == f"critical:{patient.id}:{body.event_type}:{measured_at.isoformat()}")
        )
    else:
        background.add_task(_notify_in_background, alert.id)
    return {"alert_id": uid(alert.id), "status": alert.status, "duplicate": duplicate}
