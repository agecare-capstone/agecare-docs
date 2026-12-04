"""Avisos a la familia de lo que se registra sobre el adulto mayor.

Todo lo que la cuidadora (u otro miembro) registra del paciente llega como push a los
familiares del círculo de cuidado, menos a quien lo registró. Son avisos informativos:
las alertas (caída, SOS, dosis omitida, vitales fuera de rango…) siguen su propio camino
en app.services.alerts.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CAREGIVER, FAMILY
from app.core.timeutil import tz
from app.models import CareTask, Medication, Patient, PatientMember, ScheduledDose, User
from app.services import push

BODY_MAX = 200
TASK_STATUS_TEXT = {"done": "Tarea realizada", "skipped": "Tarea omitida"}


async def notify_family(
    session: AsyncSession,
    patient: Patient,
    author: User,
    *,
    kind: str,
    title: str,
    detail: str,
    data: dict | None = None,
    roles: tuple[str, ...] = (FAMILY,),
) -> int:
    """Envía el aviso a los familiares del paciente (sin el autor). Devuelve cuántos quedaron notificados.

    kind va en data["type"] para que la app sepa de qué se trata al tocar la notificación.
    roles: a quiénes del círculo llega (por defecto, solo la familia).
    """
    family = (
        await session.scalars(
            select(PatientMember.user_id).where(
                PatientMember.patient_id == patient.id,
                PatientMember.role.in_(roles),
                PatientMember.user_id != author.id,
            )
        )
    ).all()
    if not family:
        return 0
    payload = {"type": kind, "patient_id": patient.id, **(data or {})}
    return await push.send_to_users(
        session,
        list(family),
        title=f"{title} · {patient.full_name}",
        body=f"{author.full_name}: {detail}"[:BODY_MAX],
        data={k: str(v) for k, v in payload.items() if v is not None},
    )


async def notify_shift(session: AsyncSession, patient: Patient, author: User, *, starting: bool) -> int:
    return await notify_family(
        session, patient, author,
        kind="shift_start" if starting else "shift_end",
        title="Inicio de turno" if starting else "Fin de turno",
        detail="comenzó su turno." if starting else "terminó su turno.",
    )


async def notify_task(
    session: AsyncSession, patient: Patient, author: User, task: CareTask, status: str, note: str | None = None
) -> int:
    """Tarea marcada como realizada u omitida. Volver a "pendiente" no avisa."""
    if status not in TASK_STATUS_TEXT:
        return 0
    detail = task.title if not note else f"{task.title} ({note})"
    return await notify_family(
        session, patient, author, kind="task", title=TASK_STATUS_TEXT[status], detail=detail,
        data={"task_id": task.id, "status": status},
    )


async def notify_dose(
    session: AsyncSession,
    patient: Patient,
    author: User,
    med: Medication,
    dose: ScheduledDose,
    *,
    by_elder: bool = False,
) -> int:
    """Dosis administrada o pospuesta. La omitida ya avisa como alerta (missed_dose).

    by_elder: la marcó el propio adulto mayor. Avisa a la familia y también a la cuidadora,
    para que no le vuelva a dar el remedio.
    """
    hour = dose.scheduled_at.astimezone(tz(patient.timezone)).strftime("%H:%M")
    if dose.status == "taken" and by_elder:
        return await notify_family(
            session, patient, author, kind="dose_logged", title="Remedio tomado",
            detail=f"tomó {med.name} ({med.dose}) de las {hour}.",
            data={"medication_id": med.id, "status": dose.status}, roles=(FAMILY, CAREGIVER),
        )
    if dose.status == "taken":
        title, detail = "Remedio administrado", f"dio {med.name} ({med.dose}) de las {hour}."
    elif dose.status == "postponed" and dose.postponed_until:
        until = dose.postponed_until.astimezone(tz(patient.timezone)).strftime("%H:%M")
        title, detail = "Remedio pospuesto", f"pospuso {med.name} ({med.dose}) de las {hour} hasta las {until}."
    else:
        return 0
    # Sin dose_id: en la app, un push con dose_id abre la pantalla para confirmar la toma
    # (es de la cuidadora); al familiar no le corresponde.
    return await notify_family(
        session, patient, author, kind="dose_logged", title=title, detail=detail,
        data={"medication_id": med.id, "status": dose.status},
    )
