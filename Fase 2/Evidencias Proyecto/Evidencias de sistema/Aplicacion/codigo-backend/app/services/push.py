"""Notificaciones push vía FCM HTTP v1.

Sin FCM_PROJECT_ID / FCM_SERVICE_ACCOUNT_JSON las notificaciones solo se registran
en el log (útil en desarrollo y en la demo sin Firebase configurado).
"""

import json
import logging
import time
import uuid

import httpx
import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import NotificationSetting, PushDevice

log = logging.getLogger("agecare.push")

CRITICAL_TYPES = {"fall", "sos"}
# Canal Android de máxima prioridad que crea la app (DAC05-193).
CRITICAL_CHANNEL = "critical_alerts"
_token_cache: dict[str, tuple[str, float]] = {}


async def _access_token() -> str | None:
    s = get_settings()
    if not (s.fcm_project_id and s.fcm_service_account_json):
        return None
    cached = _token_cache.get("fcm")
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    info = json.loads(s.fcm_service_account_json)
    now = int(time.time())
    assertion = jwt.encode(
        {
            "iss": info["client_email"],
            "scope": "https://www.googleapis.com/auth/firebase.messaging",
            "aud": "https://oauth2.googleapis.com/token",
            "iat": now,
            "exp": now + 3600,
        },
        info["private_key"],
        algorithm="RS256",
    )
    async with httpx.AsyncClient(timeout=10) as client:
        res = await client.post(
            "https://oauth2.googleapis.com/token",
            data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        )
        res.raise_for_status()
        token = res.json()["access_token"]
    _token_cache["fcm"] = (token, now + 3500)
    return token


def build_message(token: str, title: str, body: str, data: dict[str, str], alert_type: str | None = None) -> dict:
    """Mensaje FCM HTTP v1. Caídas y SOS van con prioridad máxima: entrega inmediata (TTL 0),
    canal crítico con sonido en Android y prioridad 10 / time-sensitive en iOS (DAC05-193)."""
    message: dict = {
        "token": token,
        "notification": {"title": title, "body": body},
        "data": data,
        "android": {"priority": "HIGH"},
    }
    if alert_type in CRITICAL_TYPES:
        message["android"] = {
            "priority": "HIGH",
            "ttl": "0s",
            "notification": {
                "channel_id": CRITICAL_CHANNEL,
                "sound": "default",
                "notification_priority": "PRIORITY_MAX",
                "visibility": "PUBLIC",
            },
        }
        message["apns"] = {
            "headers": {"apns-priority": "10", "apns-push-type": "alert"},
            "payload": {"aps": {"sound": "default", "interruption-level": "time-sensitive"}},
        }
    return {"message": message}


async def send_to_users(
    session: AsyncSession,
    user_ids: list[uuid.UUID],
    *,
    title: str,
    body: str,
    data: dict[str, str],
    alert_type: str | None = None,
) -> int:
    """Envía push a los usuarios indicados respetando sus preferencias.
    Devuelve cuántos usuarios quedaron notificados."""
    if not user_ids:
        return 0
    recipients = set(user_ids)
    if alert_type and alert_type not in CRITICAL_TYPES:
        disabled = await session.scalars(
            select(NotificationSetting.user_id).where(
                NotificationSetting.user_id.in_(recipients),
                NotificationSetting.alert_type == alert_type,
                NotificationSetting.push_enabled.is_(False),
            )
        )
        recipients -= set(disabled.all())
    if not recipients:
        return 0

    devices = (
        await session.scalars(
            select(PushDevice).where(PushDevice.user_id.in_(recipients), PushDevice.is_active.is_(True))
        )
    ).all()
    try:
        token = await _access_token()
    except Exception:
        log.exception("No se pudo obtener el token de FCM")
        token = None

    if token is None:
        log.info("PUSH (sin FCM) a %d usuario(s): %s — %s %s", len(recipients), title, body, data)
        return len(recipients)

    # Diagnóstico: sin dispositivos activos el push no sale aunque haya destinatarios.
    kind = data.get("type", "?")
    with_device = {d.user_id for d in devices}
    log.info(
        "PUSH %s '%s': %d usuario(s), %d dispositivo(s); sin dispositivo: %s",
        kind, title, len(recipients), len(devices), sorted(str(u) for u in recipients - with_device) or "-",
    )

    url = f"https://fcm.googleapis.com/v1/projects/{get_settings().fcm_project_id}/messages:send"
    sent = 0
    async with httpx.AsyncClient(timeout=10) as client:
        for device in devices:
            message = build_message(device.push_token, title, body, data, alert_type)
            try:
                res = await client.post(url, json=message, headers={"Authorization": f"Bearer {token}"})
                if res.status_code == 404:
                    device.is_active = False  # token caducado
                    log.info("FCM 404: dispositivo %s desactivado (token caducado)", device.id)
                elif res.status_code >= 400:
                    log.warning("FCM %s (dispositivo %s): %s", res.status_code, device.id, res.text[:300])
                else:
                    sent += 1
            except httpx.HTTPError:
                log.exception("Error enviando push")
    log.info("PUSH %s: FCM aceptó %d de %d", kind, sent, len(devices))
    return len(recipients)
