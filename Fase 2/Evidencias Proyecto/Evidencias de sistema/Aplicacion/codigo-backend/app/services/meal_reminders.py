"""Aviso al adulto mayor 5 minutos antes de cada comida de su horario.

La familia (o la cuidadora) arma el horario de comidas como tareas diarias de categoría "meal"
("Almuerzo" a las 13:00). Cinco minutos antes, el adulto mayor recibe un push para que se prepare
y, al terminar, toque "Ya comí". Si esa comida ya quedó registrada hoy, no se avisa.
"""

import unicodedata
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import local_day_bounds, now_utc, tz
from app.models import CareTask, MealLog, Patient, PatientMember
from app.services import push

PRE_REMINDER = timedelta(minutes=5)

# Título de la tarea → tipo de comida de la bitácora de alimentación.
MEAL_FROM_TITLE = {
    "desayuno": "breakfast",
    "almuerzo": "lunch",
    "once": "snack",
    "colacion": "snack",
    "merienda": "snack",
    "cena": "dinner",
    "comida": "dinner",
}


def meal_type_from_title(title: str) -> str | None:
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower().strip()
    return MEAL_FROM_TITLE.get(plain)


async def send_meal_reminders(session: AsyncSession, now: datetime | None = None) -> int:
    """Avisa al adulto mayor 5 min antes de cada comida de hoy. Devuelve cuántas comidas se avisaron."""
    now = now or now_utc()
    rows = (
        await session.execute(
            select(CareTask, Patient)
            .join(Patient, Patient.id == CareTask.patient_id)
            .where(
                CareTask.category == "meal",
                CareTask.archived_at.is_(None),
                CareTask.time_of_day.is_not(None),
                Patient.deleted_at.is_(None),
            )
        )
    ).all()
    sent = 0
    for task, patient in rows:
        zone = tz(patient.timezone)
        today = now.astimezone(zone).date()
        applies = (task.recurrence == "daily" and task.start_date <= today) or (
            task.recurrence == "once" and task.start_date == today
        )
        if not applies or task.reminder_sent_on == today:
            continue
        at = datetime.combine(today, task.time_of_day, tzinfo=zone)
        if not (at - PRE_REMINDER <= now < at):
            continue
        task.reminder_sent_on = today
        if await _already_logged(session, patient, task, today):
            continue
        elders = list(
            (
                await session.scalars(
                    select(PatientMember.user_id).where(
                        PatientMember.patient_id == patient.id, PatientMember.role == "elder"
                    )
                )
            ).all()
        )
        if not elders:
            continue
        hour = at.strftime("%H:%M")
        await push.send_to_users(
            session,
            elders,
            title=f"En 5 minutos: {task.title}",
            body=f"A las {hour} es tu {task.title.lower()}. Cuando termines, toca \"Ya comí\".",
            data={"type": "meal_reminder", "patient_id": str(patient.id), "task_id": str(task.id)},
        )
        sent += 1
    return sent


async def _already_logged(session: AsyncSession, patient: Patient, task: CareTask, day) -> bool:
    meal_type = meal_type_from_title(task.title)
    if meal_type is None:
        return False
    start, end = local_day_bounds(day, patient.timezone)
    found = await session.scalar(
        select(MealLog.id).where(
            MealLog.patient_id == patient.id,
            MealLog.meal_type == meal_type,
            MealLog.logged_at.between(start, end),
        ).limit(1)
    )
    return found is not None
