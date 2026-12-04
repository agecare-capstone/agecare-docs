"""Generación de dosis programadas y vigilancia de ventanas vencidas (secciones 6 y 16.1)."""

import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import dt, now_utc, parse_hhmm, tz, uid
from app.models import Medication, Patient, PatientMember, ScheduledDose, UserPreference
from app.services import push
from app.services.alerts import create_alert

# Un recordatorio que no salió a tiempo (API caída) se descarta pasado este margen:
# avisar "es hora de tu remedio" horas después confunde más de lo que ayuda.
REMINDER_MAX_DELAY = timedelta(minutes=30)

# Aviso previo a la cuidadora y la familia, y aviso si la toma sigue sin confirmar.
PRE_REMINDER = timedelta(minutes=5)
LATE_REMINDER = timedelta(minutes=5)

GENERATION_DAYS = 7


def medication_out(m: Medication) -> dict:
    active = m.discontinued_at is None and (m.end_date is None or m.end_date >= date.today())
    return {
        # Contrato (MedicationOut, sección 6.2)
        "medication_id": uid(m.id),
        "name": m.name,
        "dose": m.dose,
        "instructions": m.instructions,
        "times": m.times,
        "days_of_week": m.days_of_week,
        "start_date": m.start_date.isoformat(),
        "end_date": m.end_date.isoformat() if m.end_date else None,
        "grace_window_min": m.grace_window_min,
        "prescribed_by": uid(m.prescribed_by),
        "is_active": active,
        "created_at": dt(m.created_at),
        # Compatibilidad con la app actual
        "id": uid(m.id),
        "unit": "",
        "form": m.form or "",
        "schedule": m.times,
        "active": active,
    }


def dose_out(dose: ScheduledDose, med: Medication | None) -> dict:
    return {
        "dose_id": uid(dose.id),
        "medication_id": uid(dose.medication_id),
        "medication_name": med.name if med else "",
        "dose": med.dose if med else None,
        "scheduled_at": dt(dose.scheduled_at),
        "status": dose.status,
        "logged_by": uid(dose.logged_by),
        "logged_at": dt(dose.logged_at),
        "reason": dose.reason,
        "postponed_until": dt(dose.postponed_until),
        # Compatibilidad con la app actual
        "id": uid(dose.id),
        "unit": None,
    }


def _applies_on(med: Medication, day: date) -> bool:
    if day < med.start_date or (med.end_date and day > med.end_date):
        return False
    if med.days_of_week:
        return day.weekday() in med.days_of_week  # 0 = lunes
    return True


async def ensure_doses(
    session: AsyncSession, med: Medication, patient_tz: str, start: date, end: date
) -> None:
    """Crea (idempotente) las dosis de un medicamento entre start y end (fechas locales)."""
    if med.discontinued_at is not None:
        return
    zone = tz(patient_tz)
    # Nunca se crean tomas anteriores al alta del medicamento: quedarían "no tomadas"
    # al instante y dispararían alertas falsas al familiar.
    not_before = med.created_at or now_utc()
    rows = []
    day = start
    while day <= end:
        if _applies_on(med, day):
            for hhmm in med.times:
                scheduled = datetime.combine(day, parse_hhmm(hhmm), tzinfo=zone).astimezone(UTC)
                if scheduled < not_before:
                    continue
                rows.append(
                    {
                        "id": uuid.uuid4(),
                        "medication_id": med.id,
                        "scheduled_at": scheduled,
                        "status": "pending",
                    }
                )
        day += timedelta(days=1)
    if rows:
        await session.execute(
            insert(ScheduledDose).values(rows).on_conflict_do_nothing(
                index_elements=["medication_id", "scheduled_at"]
            )
        )


async def ensure_patient_doses_for(session: AsyncSession, patient: Patient, day: date) -> None:
    meds = (
        await session.scalars(
            select(Medication).where(Medication.patient_id == patient.id, Medication.discontinued_at.is_(None))
        )
    ).all()
    for med in meds:
        await ensure_doses(session, med, patient.timezone, day, day)


async def regenerate_future(session: AsyncSession, med: Medication, patient_tz: str) -> None:
    """Las dosis futuras pendientes se regeneran; las pasadas no se alteran (sección 6.3)."""
    now = now_utc()
    await session.execute(
        delete(ScheduledDose).where(
            ScheduledDose.medication_id == med.id,
            ScheduledDose.scheduled_at > now,
            ScheduledDose.status == "pending",
        )
    )
    today = now.astimezone(tz(patient_tz)).date()
    await ensure_doses(session, med, patient_tz, today, today + timedelta(days=GENERATION_DAYS))
    # Las dosis de hoy anteriores a "ahora" no deben recrearse como pendientes nuevas.


async def alert_missed_dose(session: AsyncSession, patient: Patient, med: Medication, dose: ScheduledDose) -> bool:
    """Alerta missed_dose cuando la cuidadora marca una dosis como omitida. Devuelve True si se creó."""
    local = dose.scheduled_at.astimezone(tz(patient.timezone)).strftime("%H:%M")
    alert = await create_alert(
        session,
        patient_id=patient.id,
        type="missed_dose",
        severity="warning",
        title=f"Dosis omitida: {med.name}",
        detail=f"La toma de {med.name} ({med.dose}) de las {local} no se administró. Motivo: {dose.reason}",
        payload={"dose_id": str(dose.id), "medication_id": str(med.id), "reason": dose.reason},
        dedupe_key=f"missed_dose:{dose.id}",
    )
    return alert is not None


async def mark_overdue(session: AsyncSession, patient_id: uuid.UUID | None = None) -> int:
    """Marca como 'missed' las dosis vencidas (scheduled_at + ventana) y genera la alerta missed_dose."""
    now = now_utc()
    stmt = (
        select(ScheduledDose, Medication, Patient)
        .join(Medication, Medication.id == ScheduledDose.medication_id)
        .join(Patient, Patient.id == Medication.patient_id)
        .where(ScheduledDose.status.in_(["pending", "postponed"]), ScheduledDose.scheduled_at < now)
    )
    if patient_id:
        stmt = stmt.where(Medication.patient_id == patient_id)
    count = 0
    for dose, med, patient in (await session.execute(stmt)).all():
        due = dose.postponed_until if dose.status == "postponed" and dose.postponed_until else dose.scheduled_at
        if due + timedelta(minutes=med.grace_window_min) > now:
            continue
        dose.status = "missed"
        dose.reason = dose.reason or "No se confirmó dentro de la ventana de la toma."
        count += 1
        local = dose.scheduled_at.astimezone(tz(patient.timezone)).strftime("%H:%M")
        await create_alert(
            session,
            patient_id=patient.id,
            type="missed_dose",
            severity="warning",
            title=f"Dosis no confirmada: {med.name}",
            detail=f"{patient.full_name} no tiene confirmada la toma de {med.name} ({med.dose}) de las {local}.",
            payload={"dose_id": str(dose.id), "medication_id": str(med.id)},
            dedupe_key=f"missed_dose:{dose.id}",
        )
    return count


def _remind_at(dose: ScheduledDose) -> datetime:
    """Hora de aviso: la de la toma o, si se pospuso, la nueva hora."""
    if dose.status == "postponed" and dose.postponed_until:
        return dose.postponed_until
    return dose.scheduled_at


async def _reminder_recipients(session: AsyncSession, patient_id: uuid.UUID) -> tuple[list, list, list]:
    """(adultos mayores, cuidadoras, familiares) del paciente, sin quienes apagaron los recordatorios de medicación."""
    rows = (
        await session.execute(
            select(PatientMember.user_id, PatientMember.role).where(
                PatientMember.patient_id == patient_id, PatientMember.role.in_(["elder", "caregiver", "family"])
            )
        )
    ).all()
    muted = set(
        (
            await session.scalars(
                select(UserPreference.user_id).where(
                    UserPreference.user_id.in_([u for u, _ in rows]), UserPreference.medication_reminders.is_(False)
                )
            )
        ).all()
    ) if rows else set()
    elders = [u for u, r in rows if r == "elder" and u not in muted]
    caregivers = [u for u, r in rows if r == "caregiver" and u not in muted]
    family = [u for u, r in rows if r == "family" and u not in muted]
    return elders, caregivers, family


async def send_due_reminders(session: AsyncSession, now: datetime | None = None) -> int:
    """Avisa al adulto mayor, a las cuidadoras y a la familia cuando llega la hora de una toma.

    Las tomas del mismo paciente a la misma hora van en un solo aviso. Cada dosis se avisa
    una vez (y otra vez si se pospone). Devuelve cuántas dosis se avisaron.
    """
    now = now or now_utc()
    stmt = (
        select(ScheduledDose, Medication, Patient)
        .join(Medication, Medication.id == ScheduledDose.medication_id)
        .join(Patient, Patient.id == Medication.patient_id)
        .where(
            ScheduledDose.status.in_(["pending", "postponed"]),
            Medication.discontinued_at.is_(None),
            Patient.deleted_at.is_(None),
            ScheduledDose.scheduled_at > now - timedelta(hours=5),  # 4 h de posposición máx. + margen
            ScheduledDose.scheduled_at <= now + timedelta(minutes=1),
        )
    )
    groups: dict[tuple, list] = {}
    for dose, med, patient in (await session.execute(stmt)).all():
        at = _remind_at(dose)
        if at > now or now - at > REMINDER_MAX_DELAY:
            continue
        if dose.reminder_sent_at is not None and dose.reminder_sent_at >= at:
            continue
        groups.setdefault((patient.id, at), []).append((dose, med, patient))

    for (_, at), items in groups.items():
        patient = items[0][2]
        hour = at.astimezone(tz(patient.timezone)).strftime("%H:%M")
        names = ", ".join(f"{m.name} {m.dose}" for _, m, _ in items)
        elders, caregivers, family = await _reminder_recipients(session, patient.id)
        single = items[0][0] if len(items) == 1 else None
        base = {"type": "dose_reminder", "patient_id": str(patient.id), "scheduled_at": at.isoformat()}
        plural = len(items) > 1
        await push.send_to_users(
            session, elders,
            title="Hora de tus remedios" if plural else "Hora de tu remedio",
            body=f"Son las {hour}: toma {names}.",
            # Sin dose_id: en la app, dose_id abre la confirmación de la toma, que es de la cuidadora.
            data=base,
        )
        await push.send_to_users(
            session, caregivers,
            title=f"Hora del remedio · {patient.full_name}",
            body=f"{hour}: {names}. Confirma cuando se lo des.",
            data={**base, "dose_id": str(single.id)} if single else base,
        )
        # La familia se entera de la hora de la toma; sin dose_id (confirmarla es de la cuidadora).
        await push.send_to_users(
            session, family,
            title=f"Hora del remedio · {patient.full_name}",
            body=f"{hour}: le toca {names}.",
            data=base,
        )
        for dose, _, _ in items:
            dose.reminder_sent_at = now
    return sum(len(v) for v in groups.values())


async def _caregivers_and_family(session: AsyncSession, patient_id: uuid.UUID) -> tuple[list, list]:
    """(cuidadoras, familiares) del paciente, sin quienes apagaron los recordatorios de medicación."""
    rows = (
        await session.execute(
            select(PatientMember.user_id, PatientMember.role).where(
                PatientMember.patient_id == patient_id, PatientMember.role.in_(["caregiver", "family"])
            )
        )
    ).all()
    muted = set(
        (
            await session.scalars(
                select(UserPreference.user_id).where(
                    UserPreference.user_id.in_([u for u, _ in rows]), UserPreference.medication_reminders.is_(False)
                )
            )
        ).all()
    ) if rows else set()
    caregivers = [u for u, r in rows if r == "caregiver" and u not in muted]
    family = [u for u, r in rows if r == "family" and u not in muted]
    return caregivers, family


async def _open_doses(session: AsyncSession, now: datetime) -> list[tuple]:
    """Dosis pendientes o pospuestas cuya hora de aviso está cerca de `now` (±5 h por las posposiciones)."""
    stmt = (
        select(ScheduledDose, Medication, Patient)
        .join(Medication, Medication.id == ScheduledDose.medication_id)
        .join(Patient, Patient.id == Medication.patient_id)
        .where(
            ScheduledDose.status.in_(["pending", "postponed"]),
            Medication.discontinued_at.is_(None),
            Patient.deleted_at.is_(None),
            ScheduledDose.scheduled_at > now - timedelta(hours=5),
            ScheduledDose.scheduled_at <= now + PRE_REMINDER + timedelta(minutes=1),
        )
    )
    return list((await session.execute(stmt)).all())


async def send_pre_reminders(session: AsyncSession, now: datetime | None = None) -> int:
    """5 minutos antes de la toma avisa a la cuidadora y a la familia.

    Las tomas del mismo paciente a la misma hora van en un solo aviso. Cada dosis se avisa una
    vez (y otra vez si se pospone). Devuelve cuántas dosis se avisaron.
    """
    now = now or now_utc()
    groups: dict[tuple, list] = {}
    for dose, med, patient in await _open_doses(session, now):
        at = _remind_at(dose)
        if not (at - PRE_REMINDER <= now < at):
            continue
        if dose.pre_reminder_sent_at is not None and dose.pre_reminder_sent_at >= at - PRE_REMINDER:
            continue
        groups.setdefault((patient.id, at), []).append((dose, med, patient))

    for (_, at), items in groups.items():
        patient = items[0][2]
        hour = at.astimezone(tz(patient.timezone)).strftime("%H:%M")
        names = ", ".join(f"{m.name} {m.dose}" for _, m, _ in items)
        caregivers, family = await _caregivers_and_family(session, patient.id)
        data = {"type": "dose_pre_reminder", "patient_id": str(patient.id), "scheduled_at": at.isoformat()}
        title = f"En 5 minutos · {patient.full_name}"
        body = f"A las {hour} toca {names}."
        await push.send_to_users(session, caregivers, title=title, body=body, data=data)
        await push.send_to_users(session, family, title=title, body=body, data=data)
        for dose, _, _ in items:
            dose.pre_reminder_sent_at = now
    return sum(len(v) for v in groups.values())


async def send_late_reminders(session: AsyncSession, now: datetime | None = None) -> int:
    """5 minutos después de la toma, si sigue sin confirmar, avisa a la cuidadora y a la familia.

    Una toma administrada u omitida ya no está pendiente y no se avisa. Devuelve cuántas dosis se avisaron.
    """
    now = now or now_utc()
    groups: dict[tuple, list] = {}
    for dose, med, patient in await _open_doses(session, now):
        at = _remind_at(dose)
        if not (at + LATE_REMINDER <= now <= at + LATE_REMINDER + REMINDER_MAX_DELAY):
            continue
        if dose.late_reminder_sent_at is not None and dose.late_reminder_sent_at >= at:
            continue
        groups.setdefault((patient.id, at), []).append((dose, med, patient))

    for (_, at), items in groups.items():
        patient = items[0][2]
        hour = at.astimezone(tz(patient.timezone)).strftime("%H:%M")
        names = ", ".join(f"{m.name} {m.dose}" for _, m, _ in items)
        caregivers, family = await _caregivers_and_family(session, patient.id)
        single = items[0][0] if len(items) == 1 else None
        base = {"type": "dose_late_reminder", "patient_id": str(patient.id), "scheduled_at": at.isoformat()}
        title = f"Remedio sin confirmar · {patient.full_name}"
        body = f"La toma de las {hour} ({names}) aún no se confirma."
        # Solo la cuidadora recibe dose_id: en la app abre la confirmación de la toma.
        await push.send_to_users(
            session, caregivers, title=title, body=body,
            data={**base, "dose_id": str(single.id)} if single else base,
        )
        await push.send_to_users(session, family, title=title, body=body, data=base)
        for dose, _, _ in items:
            dose.late_reminder_sent_at = now
    return sum(len(v) for v in groups.values())
