"""Procesos en segundo plano (sección 16.1), ejecutados dentro de la API cada N segundos:

- Generador de dosis: asegura las dosis de hoy y mañana de cada medicamento activo.
- Recordatorio de toma: a la hora de cada dosis avisa al adulto mayor, a sus cuidadoras y a la familia.
- Avisos de 5 minutos: antes de la toma, y después si sigue sin confirmar, a cuidadoras y familia.
- Vigilante de ventanas: marca dosis vencidas como 'missed' y genera la alerta missed_dose.
- Vigilante de wearable: alerta wearable_offline si no hay datos en más de 2 horas.
- Aviso de comida: 5 min antes de cada comida del horario avisa al adulto mayor.
- Vigilante de ingesta (DAC05-95): alerta no_intake si pasan X horas sin comida ni líquidos.
- Cierre de turnos: cierra el turno de la cuidadora 30 min después de terminar si no marcó salida.

En producción con varias réplicas conviene moverlo a un job programado de Container Apps.
"""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select

from app.core.config import get_settings
from app.core.timeutil import local_today, now_utc
from app.db.session import SessionLocal
from app.models import Medication, Patient, Wearable
from app.services.alerts import create_alert
from app.services.checkins import close_finished_shifts
from app.services.doses import (
    ensure_doses,
    mark_overdue,
    send_due_reminders,
    send_late_reminders,
    send_pre_reminders,
)
from app.services.meal_reminders import send_meal_reminders
from app.services.nutrition import check_no_intake

log = logging.getLogger("agecare.jobs")


async def run_once() -> None:
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(Medication, Patient)
                .join(Patient, Patient.id == Medication.patient_id)
                .where(Medication.discontinued_at.is_(None), Patient.deleted_at.is_(None))
            )
        ).all()
        for med, patient in rows:
            today = local_today(patient.timezone)
            await ensure_doses(session, med, patient.timezone, max(today, med.start_date), today + timedelta(days=1))
        # Aviso 5 min antes, a la hora y 5 min después si sigue sin confirmar; al final, las
        # vencidas pasan a omitidas (así el aviso de los 5 min sale aunque la ventana sea de 5 min).
        await send_pre_reminders(session)
        await send_due_reminders(session)
        await send_late_reminders(session)
        await mark_overdue(session)

        stale_before = now_utc() - timedelta(hours=2)
        wearables = (
            await session.execute(
                select(Wearable, Patient)
                .join(Patient, Patient.id == Wearable.patient_id)
                .where(Wearable.is_active.is_(True), Wearable.last_sync_at.is_not(None), Wearable.last_sync_at < stale_before)
            )
        ).all()
        for w, patient in wearables:
            await create_alert(
                session,
                patient_id=patient.id,
                type="wearable_offline",
                severity="warning",
                title=f"Wearable sin datos: {patient.full_name}",
                detail="El wearable no envía datos hace más de 2 horas. Revisa la batería y la conexión.",
                payload={"wearable_id": str(w.id), "last_sync_at": w.last_sync_at.isoformat()},
                dedupe_key=f"wearable_offline:{w.id}:{w.last_sync_at.isoformat()}",
            )
        await send_meal_reminders(session)
        await check_no_intake(session)
        await close_finished_shifts(session)
        await session.commit()


async def loop() -> None:
    interval = get_settings().background_jobs_interval_sec
    while True:
        try:
            await run_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Error en procesos en segundo plano")
        await asyncio.sleep(interval)
