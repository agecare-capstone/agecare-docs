"""Turnos de la cuidadora: entrada (check-in) y salida (check-out) (DAC05-202, DAC05-203).

Turnos de 8 horas (pedido del equipo): mañana de 08:00 a 16:00 y tarde de 16:00 a 24:00,
en la hora local del paciente. Un check-in antes de las 16:00 cuenta como turno mañana y
desde las 16:00 como turno tarde. Si la cuidadora olvida marcar la salida, el turno se
cierra solo 30 minutos después de terminar.
"""

import uuid
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import dt, now_utc, tz, uid
from app.models import CaregiverCheckin, Patient

DEFAULT_TZ = "America/Santiago"
MORNING = ("Mañana", time(8, 0), time(16, 0))
AFTERNOON = ("Tarde", time(16, 0), None)  # termina a medianoche (24:00)
AUTO_CLOSE_GRACE = timedelta(minutes=30)


def shift_for(when: datetime, tz_name: str = DEFAULT_TZ) -> dict:
    """Turno al que pertenece un momento (en UTC), según la hora local del paciente."""
    local = when.astimezone(tz(tz_name))
    if local.time() < MORNING[2]:
        name, start, end = MORNING
        ends_at = datetime.combine(local.date(), end, tzinfo=local.tzinfo)
    else:
        name, start, end = AFTERNOON
        ends_at = datetime.combine(local.date() + timedelta(days=1), time(0, 0), tzinfo=local.tzinfo)
    return {
        "name": name,
        "start": start.strftime("%H:%M"),
        "end": end.strftime("%H:%M") if end else "24:00",
        "ends_at": dt(ends_at),
    }


def shift_end(when: datetime, tz_name: str = DEFAULT_TZ) -> datetime:
    return datetime.fromisoformat(shift_for(when, tz_name)["ends_at"].replace("Z", "+00:00"))


async def open_checkin(session: AsyncSession, caregiver_id: uuid.UUID, patient_id: uuid.UUID) -> CaregiverCheckin | None:
    """Turno abierto (sin check-out) de la cuidadora con el paciente, si existe."""
    return await session.scalar(
        select(CaregiverCheckin).where(
            CaregiverCheckin.caregiver_id == caregiver_id,
            CaregiverCheckin.patient_id == patient_id,
            CaregiverCheckin.check_out_at.is_(None),
        )
    )


async def start_shift(
    session: AsyncSession, caregiver_id: uuid.UUID, patient_id: uuid.UUID, notes: str | None = None
) -> CaregiverCheckin:
    checkin = CaregiverCheckin(caregiver_id=caregiver_id, patient_id=patient_id, check_in_at=now_utc(), notes=notes)
    session.add(checkin)
    await session.flush()
    return checkin


def end_shift(checkin: CaregiverCheckin, notes: str | None = None) -> CaregiverCheckin:
    checkin.check_out_at = now_utc()
    if notes:
        checkin.notes = f"{checkin.notes}\n{notes}" if checkin.notes else notes
    return checkin


async def close_finished_shifts(session: AsyncSession, now: datetime | None = None) -> int:
    """Cierra los turnos que quedaron abiertos 30 minutos después de terminar (olvido de
    marcar la salida). La salida queda a la hora de término del turno. Devuelve cuántos cerró."""
    now = now or now_utc()
    rows = (
        await session.execute(
            select(CaregiverCheckin, Patient.timezone)
            .join(Patient, Patient.id == CaregiverCheckin.patient_id)
            .where(CaregiverCheckin.check_out_at.is_(None))
        )
    ).all()
    closed = 0
    for checkin, tz_name in rows:
        end = shift_end(checkin.check_in_at, tz_name or DEFAULT_TZ)
        if now >= end + AUTO_CLOSE_GRACE:
            checkin.check_out_at = end
            note = f"Cierre automático al terminar el turno ({shift_for(checkin.check_in_at, tz_name)['end']})."
            checkin.notes = f"{checkin.notes}\n{note}" if checkin.notes else note
            closed += 1
    return closed


def checkin_out(c: CaregiverCheckin, tz_name: str = DEFAULT_TZ) -> dict:
    end = c.check_out_at or now_utc()
    return {
        "checkin_id": uid(c.id),
        "caregiver_id": uid(c.caregiver_id),
        "patient_id": uid(c.patient_id),
        "check_in_at": dt(c.check_in_at),
        "check_out_at": dt(c.check_out_at),
        "notes": c.notes,
        "is_open": c.check_out_at is None,
        "elapsed_minutes": int((end - c.check_in_at).total_seconds() // 60),
        "shift": shift_for(c.check_in_at, tz_name),
    }
