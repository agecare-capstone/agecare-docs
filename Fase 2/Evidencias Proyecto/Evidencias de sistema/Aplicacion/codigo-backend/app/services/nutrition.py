"""Alimentación e hidratación (DAC05-95): configuración por paciente y aviso de "sin ingesta"."""

import uuid
from datetime import datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import now_utc, tz
from app.models import FluidLog, MealLog, NutritionSettings, Patient
from app.services.alerts import create_alert

DEFAULT_GOAL_ML = 1500
DEFAULT_GLASS_ML = 250
# El aviso solo se envía de día (hora local del paciente), para no despertar a la familia.
ALERT_DAY_START = time(8, 0)
ALERT_DAY_END = time(21, 0)


async def settings_for(session: AsyncSession, patient_id: uuid.UUID) -> NutritionSettings:
    """Configuración del paciente; si no existe, la crea con los valores por defecto (sin aviso)."""
    current = await session.get(NutritionSettings, patient_id)
    if current is None:
        current = NutritionSettings(
            patient_id=patient_id,
            hydration_goal_ml=DEFAULT_GOAL_ML,
            glass_ml=DEFAULT_GLASS_ML,
            no_intake_alert_hours=None,
            updated_at=now_utc(),
        )
        session.add(current)
        await session.flush()
    return current


async def last_intake_at(session: AsyncSession, patient_id: uuid.UUID) -> datetime | None:
    meal = await session.scalar(select(func.max(MealLog.logged_at)).where(MealLog.patient_id == patient_id))
    fluid = await session.scalar(select(func.max(FluidLog.logged_at)).where(FluidLog.patient_id == patient_id))
    values = [v for v in (meal, fluid) if v is not None]
    return max(values) if values else None


async def check_no_intake(session: AsyncSession, now: datetime | None = None) -> int:
    """Crea una alerta no_intake por cada paciente que pasó más de X horas sin comer ni beber.

    Cuenta desde la última ingesta o, si hoy no hay ninguna, desde las 08:00 locales. Una sola
    alerta por cada periodo sin ingesta (dedupe por la hora de referencia). Devuelve cuántas creó.
    """
    now = now or now_utc()
    rows = (
        await session.execute(
            select(NutritionSettings, Patient)
            .join(Patient, Patient.id == NutritionSettings.patient_id)
            .where(NutritionSettings.no_intake_alert_hours.is_not(None), Patient.deleted_at.is_(None))
        )
    ).all()
    created = 0
    for cfg, patient in rows:
        local_now = now.astimezone(tz(patient.timezone))
        if not (ALERT_DAY_START <= local_now.time() <= ALERT_DAY_END):
            continue
        day_start = datetime.combine(local_now.date(), ALERT_DAY_START, tzinfo=local_now.tzinfo)
        last = await last_intake_at(session, patient.id)
        reference = max(last, day_start) if last else day_start
        hours = cfg.no_intake_alert_hours
        if now - reference < timedelta(hours=hours):
            continue
        alert = await create_alert(
            session,
            patient_id=patient.id,
            type="no_intake",
            severity="warning",
            title=f"Sin registro de comida ni líquidos: {patient.full_name}",
            detail=f"Pasaron más de {hours} horas sin registrar comida ni líquidos. Revisa si comió o tomó agua.",
            payload={"last_intake_at": last.isoformat() if last else None, "hours": hours},
            dedupe_key=f"no_intake:{patient.id}:{reference.isoformat()}",
        )
        created += alert is not None
    return created
