"""Sección 3 (perfil y dispositivos), 5.8 (tablero) y 9.4–9.5 (preferencias de notificación)."""

import logging
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession
from app.core.errors import ApiError
from app.core.timeutil import now_utc, uid
from app.models import NotificationSetting, Patient, PatientMember, PushDevice, UserPreference
from app.services.patients import user_out
from app.services.wellbeing import quick_status

router = APIRouter(tags=["Autenticación y cuenta"])
log = logging.getLogger("agecare.push")

ALERT_TYPES = ["fall", "vital_out_of_range", "missed_dose", "sos", "wearable_offline", "no_intake"]
LOCKED = {"fall", "sos"}
APP_PREF_KEYS = {"alerts_push", "alerts_email", "medication_reminders", "chat_push", "digest_daily"}
APP_PREF_DEFAULTS = {
    "alerts_push": True, "alerts_email": False, "medication_reminders": True, "chat_push": True, "digest_daily": False,
}


class ProfilePatch(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=20)
    avatar_url: str | None = Field(default=None, max_length=1024)
    locale: str | None = Field(default=None, max_length=10)


class DeviceIn(BaseModel):
    push_token: str | None = Field(default=None, max_length=4096)
    token: str | None = Field(default=None, max_length=4096, description="Alias usado por la app actual")
    platform: Literal["ios", "android"]
    app_version: str | None = None


class NotifSettingIn(BaseModel):
    alert_type: Literal["fall", "vital_out_of_range", "missed_dose", "sos", "wearable_offline", "no_intake"]
    push_enabled: bool


class NotifSettingsIn(BaseModel):
    model_config = ConfigDict(extra="allow")  # la app actual envía preferencias planas
    items: list[NotifSettingIn] | None = None


@router.get("/users/me", summary="Obtener mi perfil")
async def get_me(user: CurrentUser, session: DbSession) -> dict:
    return await user_out(session, user)


@router.patch("/users/me", summary="Actualizar mi perfil")
async def patch_me(body: ProfilePatch, user: CurrentUser, session: DbSession) -> dict:
    for field, value in body.model_dump(exclude_unset=True).items():
        if field == "full_name" and value is None:
            continue
        setattr(user, field, value)
    user.updated_at = now_utc()
    return await user_out(session, user)


@router.post("/users/me/devices", status_code=201, summary="Registrar dispositivo push")
async def register_device(body: DeviceIn, user: CurrentUser, session: DbSession) -> dict:
    token = body.push_token or body.token
    if not token:
        raise ApiError(422, "VALIDATION_ERROR", "Hay datos inválidos en la solicitud. Revisa los campos marcados.",
                       [{"field": "push_token", "message": "Campo obligatorio", "type": "missing"}])
    device = await session.scalar(select(PushDevice).where(PushDevice.push_token == token))
    if device is None:
        device = PushDevice(user_id=user.id, push_token=token, platform=body.platform)
        session.add(device)
    device.user_id = user.id
    device.platform = body.platform
    device.app_version = body.app_version
    device.is_active = True
    await session.flush()
    log.info("Dispositivo push registrado: usuario %s, %s, dispositivo %s", user.id, body.platform, device.id)
    return {"device_id": uid(device.id)}


async def _settings_out(session: DbSession, user) -> dict:
    rows = await session.scalars(select(NotificationSetting).where(NotificationSetting.user_id == user.id))
    current = {s.alert_type: s.push_enabled for s in rows.all()}
    items = [
        {"alert_type": t, "push_enabled": True if t in LOCKED else current.get(t, True), "is_locked": t in LOCKED}
        for t in ALERT_TYPES
    ]
    pref = await session.get(UserPreference, user.id)
    prefs = {k: getattr(pref, k) for k in APP_PREF_KEYS} if pref else dict(APP_PREF_DEFAULTS)
    return {"items": items, **prefs}


@router.get("/users/me/notification-settings", summary="Consultar preferencias de notificación")
async def get_notification_settings(user: CurrentUser, session: DbSession) -> dict:
    return await _settings_out(session, user)


@router.put("/users/me/notification-settings", summary="Actualizar preferencias de notificación")
async def put_notification_settings(body: NotifSettingsIn, user: CurrentUser, session: DbSession) -> dict:
    for item in body.items or []:
        if item.alert_type in LOCKED and not item.push_enabled:
            raise ApiError(400, "CRITICAL_ALERT_LOCKED", "Las alertas de caída y SOS no pueden desactivarse.")
    for item in body.items or []:
        setting = await session.scalar(
            select(NotificationSetting).where(
                NotificationSetting.user_id == user.id, NotificationSetting.alert_type == item.alert_type
            )
        )
        if setting is None:
            session.add(NotificationSetting(user_id=user.id, alert_type=item.alert_type, push_enabled=item.push_enabled))
        else:
            setting.push_enabled = item.push_enabled
    extra = {k: bool(v) for k, v in (body.model_extra or {}).items() if k in APP_PREF_KEYS}
    if extra:
        pref = await session.get(UserPreference, user.id)
        if pref is None:
            pref = UserPreference(user_id=user.id, **APP_PREF_DEFAULTS)
            session.add(pref)
        for key, value in extra.items():
            setattr(pref, key, value)
    await session.flush()
    return await _settings_out(session, user)


@router.get("/users/me/dashboard", tags=["Vitals y semáforo"], summary="Tablero multi-paciente")
async def dashboard(user: CurrentUser, session: DbSession, request: Request) -> dict:
    rows = await session.execute(
        select(Patient, PatientMember.role)
        .join(PatientMember, PatientMember.patient_id == Patient.id)
        .where(PatientMember.user_id == user.id, Patient.deleted_at.is_(None))
        .order_by(PatientMember.joined_at)
    )
    items = []
    for patient, role in rows.all():
        status, count, reason = await quick_status(session, patient)
        items.append(
            {
                "patient_id": uid(patient.id),
                "full_name": patient.full_name,
                "photo_url": patient.photo_url,
                "role": role,
                "wellbeing_status": status,
                "active_alerts_count": count,
                "top_reason": reason,
            }
        )
    return {"items": items}
