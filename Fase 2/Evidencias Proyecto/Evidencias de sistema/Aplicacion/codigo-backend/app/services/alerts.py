"""Motor de alertas (sección 9): creación, serialización y notificación."""

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import dt, now_utc, uid
from app.models import Alert, Patient, PatientMember
from app.services import push

# La app actual usa 'medication_missed'; el contrato usa 'missed_dose'.
APP_TYPE_ALIASES = {"missed_dose": "medication_missed"}


async def create_alert(
    session: AsyncSession,
    *,
    patient_id: uuid.UUID,
    type: str,
    severity: str,
    title: str,
    detail: str,
    payload: dict | None = None,
    dedupe_key: str | None = None,
    notify: bool = True,
) -> Alert | None:
    """Crea la alerta y notifica. Con dedupe_key, no duplica alertas ya generadas."""
    values = dict(
        id=uuid.uuid4(),
        patient_id=patient_id,
        type=type,
        severity=severity,
        title=title,
        detail=detail,
        payload=payload or {},
        status="active",
        dedupe_key=dedupe_key,
        created_at=now_utc(),
    )
    stmt = insert(Alert).values(**values)
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(index_elements=["dedupe_key"])
    result = await session.execute(stmt.returning(Alert.id))
    alert_id = result.scalar_one_or_none()
    if alert_id is None:
        return None
    alert = await session.get(Alert, alert_id)
    if notify:
        await notify_alert(session, alert)
    return alert


async def notify_alert(session: AsyncSession, alert: Alert) -> int:
    """Notifica a familiares y cuidadoras del paciente. Devuelve cuántos familiares se notificaron."""
    rows = await session.execute(
        select(PatientMember.user_id, PatientMember.role).where(
            PatientMember.patient_id == alert.patient_id,
            PatientMember.role.in_(["family", "caregiver"]),
        )
    )
    members = rows.all()
    family = [u for u, r in members if r == "family"]
    others = [u for u, r in members if r != "family"]
    data = {"type": "alert", "alert_id": str(alert.id), "patient_id": str(alert.patient_id), "alert_type": alert.type}
    notified = await push.send_to_users(
        session, family, title=alert.title, body=alert.detail, data=data, alert_type=alert.type
    )
    await push.send_to_users(session, others, title=alert.title, body=alert.detail, data=data, alert_type=alert.type)
    return notified


def alert_out(alert: Alert, patient_name: str = "") -> dict:
    return {
        # Contrato (AlertOut, sección 9.1)
        "alert_id": uid(alert.id),
        "patient_id": uid(alert.patient_id),
        "patient_name": patient_name,
        "type": alert.type,
        "severity": alert.severity,
        "title": alert.title,
        "detail": alert.detail,
        "payload": alert.payload or {},
        "status": alert.status,
        "created_at": dt(alert.created_at),
        "acknowledged_by": uid(alert.acknowledged_by),
        "resolved_at": dt(alert.resolved_at),
        # Extensiones de AgeCare (DAC05-85): los clientes del contrato las pueden ignorar.
        "resolution_note": alert.resolution_note,
        "false_alarm": alert.is_false_alarm,
        # Compatibilidad con la app actual
        "id": uid(alert.id),
        "message": alert.detail,
        "meta": alert.payload or {},
        "app_type": APP_TYPE_ALIASES.get(alert.type, alert.type),
    }


async def patient_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(select(Patient.id, Patient.full_name).where(Patient.id.in_(ids)))
    return dict(rows.all())
