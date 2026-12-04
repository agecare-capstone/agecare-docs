"""Sección 13 — Vista de la cuidadora: check-in del día, tareas, perfil, plan y trabajo."""

import uuid
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Query, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select

from app.api.deps import CAREGIVER, FAMILY, CurrentUser, DbSession, load_member, page_params
from app.core.config import get_settings
from app.core.errors import ApiError, forbidden, not_found
from app.core.timeutil import dt, local_day_bounds, local_today, now_utc, tz, uid
from app.models import (
    Alert,
    CaregiverProfile,
    CaregiverSubscription,
    CareTask,
    CareTaskCompletion,
    HandoverNote,
    Incident,
    JobOffer,
    Medication,
    Observation,
    Patient,
    PatientMember,
    ScheduledDose,
    User,
)
from app.models.domains import TASK_CATEGORIES
from app.services import checkins as shifts
from app.services.alerts import alert_out
from app.services.doses import alert_missed_dose, dose_out, ensure_patient_doses_for, mark_overdue
from app.services.family import notify_dose, notify_family, notify_shift, notify_task
from app.services.ratings import rating_for
from app.services.wellbeing import quick_status

router = APIRouter(tags=["Vista de la cuidadora"])

BENEFITS = [
    {"code": "daily_log", "name": "Bitácora diaria y relevo de turno", "included_free": True, "included_premium": True},
    {"code": "chat", "name": "Chat con la familia", "included_free": True, "included_premium": True},
    {"code": "chat_photos", "name": "Enviar fotos al grupo familiar", "included_free": False, "included_premium": True},
    {"code": "extended_reports", "name": "Historial y reportes extendidos (más de 30 días)", "included_free": False, "included_premium": True},
    {"code": "job_offers", "name": "Ofertas de trabajo", "included_free": False, "included_premium": True},
    {"code": "featured_profile", "name": "Perfil destacado en el marketplace", "included_free": False, "included_premium": True},
]


# La app envía la categoría como texto en español; se traduce al código.
CATEGORY_LABELS = {
    "alimentación": "meal",
    "comida": "meal",
    "higiene": "hygiene",
    "actividad física": "activity",
    "actividad": "activity",
    "cita médica": "appointment",
    "cita": "appointment",
    "medicación": "other",
    "compañía": "other",
    "otros": "other",
}


class TaskIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    category: Literal["meal", "hygiene", "activity", "appointment", "other"] = "other"
    title: str = Field(min_length=1, max_length=150)
    scheduled_at: datetime | None = Field(default=None, validation_alias=AliasChoices("scheduled_at", "due"))
    recurrence: Literal["once", "daily"] = "once"

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, value):
        if isinstance(value, str):
            key = value.strip().lower()
            return CATEGORY_LABELS.get(key, key if key in TASK_CATEGORIES else "other")
        return value


class TaskStatusIn(BaseModel):
    status: Literal["done", "skipped", "pending"]
    note: str | None = Field(default=None, max_length=500)

    @field_validator("status", mode="before")
    @classmethod
    def _in_progress_is_done(cls, value):
        # Versiones anteriores de la app envían "in_progress" en el primer toque
        # (respondía 422); se registra como completada.
        return "done" if value == "in_progress" else value


class CheckinCreateIn(BaseModel):
    patient_id: uuid.UUID
    notes: str | None = Field(default=None, max_length=500)


class DailyTaskPatchIn(BaseModel):
    status: Literal["pending", "completed", "skipped"]
    note: str | None = Field(default=None, max_length=500, description="Motivo, obligatorio al omitir.")
    model_config = ConfigDict(populate_by_name=True)

    day: date | None = Field(default=None, alias="date", description="Día que se marca (YYYY-MM-DD); por defecto, hoy.")


# Estado por día (care_task_completions) <-> estado de daily_tasks (DAC05-203).
TO_DAILY_STATUS = {"done": "completed", "skipped": "skipped", "pending": "pending"}
FROM_DAILY_STATUS = {v: k for k, v in TO_DAILY_STATUS.items()}


class Certification(BaseModel):
    name: str
    issuer: str | None = None
    year: int | None = None
    document_id: uuid.UUID | None = None


class ProfileIn(BaseModel):
    headline: str | None = Field(default=None, max_length=150)
    bio: str | None = None
    years_experience: int | None = Field(default=None, ge=0, le=70)
    specialties: list[str] | None = None
    languages: list[str] | None = None
    zones: list[str] | None = None
    certifications: list[Certification] | None = None
    is_listed: bool | None = None
    contact_channel: Literal["phone", "whatsapp", "email"] | None = None
    contact_value: str | None = Field(default=None, max_length=254)


class UpgradeIn(BaseModel):
    store: Literal["google_play", "app_store"] = "google_play"
    purchase_token: str = Field(default="", max_length=1024)


async def subscription(session, user_id: uuid.UUID) -> CaregiverSubscription:
    sub = await session.scalar(select(CaregiverSubscription).where(CaregiverSubscription.user_id == user_id))
    if sub is None:
        sub = CaregiverSubscription(user_id=user_id, plan="free", created_at=now_utc())
        session.add(sub)
        await session.flush()
    if sub.plan == "premium" and sub.valid_until and sub.valid_until < now_utc():
        sub.plan = "free"
    return sub


async def _require_caregiver(session, user: User) -> None:
    role = await session.scalar(
        select(PatientMember.id).where(PatientMember.user_id == user.id, PatientMember.role == CAREGIVER).limit(1)
    )
    profile = await session.scalar(select(CaregiverProfile.id).where(CaregiverProfile.user_id == user.id))
    if role is None and profile is None:
        raise forbidden()


async def _task_rows(session, patient_id: uuid.UUID, day: date) -> list[tuple[CareTask, CareTaskCompletion | None]]:
    """Tareas que aplican en el día (únicas de ese día + diarias vigentes) con su estado."""
    rows = await session.execute(
        select(CareTask, CareTaskCompletion)
        .join(
            CareTaskCompletion,
            (CareTaskCompletion.task_id == CareTask.id) & (CareTaskCompletion.task_date == day),
            isouter=True,
        )
        .where(
            CareTask.patient_id == patient_id,
            CareTask.archived_at.is_(None),
            or_(
                (CareTask.recurrence == "once") & (CareTask.start_date == day),
                (CareTask.recurrence == "daily") & (CareTask.start_date <= day),
            ),
        )
    )
    return list(rows.all())


def task_out(t: CareTask, c: CareTaskCompletion | None, day: date, tz_name: str) -> dict:
    scheduled = datetime.combine(day, t.time_of_day, tzinfo=tz(tz_name)) if t.time_of_day else None
    return {
        "task_id": uid(t.id),
        "category": t.category,
        "title": t.title,
        "scheduled_at": dt(scheduled),
        "status": c.status if c else "pending",
        "done_by": uid(c.done_by) if c else None,
        "done_at": dt(c.done_at) if c else None,
        "recurrence": t.recurrence,
        "id": uid(t.id),
        # Compatibilidad con la app actual (hora de la tarea)
        "due": dt(scheduled),
    }


def dose_task_out(d: ScheduledDose, m: Medication) -> dict:
    status = {"taken": "done", "missed": "skipped"}.get(d.status, "pending")
    return {
        "task_id": uid(d.id),
        "category": "medication",
        "title": f"{m.name} {m.dose}",
        "scheduled_at": dt(d.scheduled_at),
        "due": dt(d.scheduled_at),
        "status": status,
        "done_by": uid(d.logged_by),
        "done_at": dt(d.logged_at),
        "recurrence": "daily",
        "id": uid(d.id),
    }


async def tasks_for(session, patient: Patient, day: date) -> list[dict]:
    await ensure_patient_doses_for(session, patient, day)
    start, end = local_day_bounds(day, patient.timezone)
    doses = (
        await session.execute(
            select(ScheduledDose, Medication)
            .join(Medication, Medication.id == ScheduledDose.medication_id)
            .where(Medication.patient_id == patient.id, ScheduledDose.scheduled_at.between(start, end))
        )
    ).all()
    tasks = await _task_rows(session, patient.id, day)
    items = [dose_task_out(d, m) for d, m in doses] + [task_out(t, c, day, patient.timezone) for t, c in tasks]
    return sorted(items, key=lambda x: (x["scheduled_at"] is None, x["scheduled_at"] or ""))


async def _require_task_editor(session, user, patient_id: uuid.UUID) -> Patient:
    """Solo la cuidadora o el familiar administrador marcan tareas y registran turnos (DAC05-202);
    el resto del círculo de cuidado solo puede leer."""
    patient, member = await load_member(session, user, patient_id)
    if not (member.role == CAREGIVER or (member.role == FAMILY and member.is_owner)):
        raise ApiError(403, "FORBIDDEN", "Solo la cuidadora o el familiar administrador pueden hacer esto.")
    return patient


def _mark(task: CareTask, status: str, user_id) -> None:
    """Último estado marcado de la tarea en daily_tasks (el de cada día va en care_task_completions)."""
    task.status = TO_DAILY_STATUS[status]
    task.completed_at = now_utc() if status != "pending" else None
    task.completed_by = user_id if status != "pending" else None


def daily_task_out(t: CareTask, c: CareTaskCompletion | None, day: date) -> dict:
    return {
        "task_id": uid(t.id),
        "id": uid(t.id),
        "title": t.title,
        "category": t.category,
        "scheduled_time": t.time_of_day.strftime("%H:%M") if t.time_of_day else None,
        "date": day.isoformat(),
        "status": TO_DAILY_STATUS[c.status] if c else "pending",
        "completed_at": dt(c.done_at) if c else None,
        "completed_by": uid(c.done_by) if c else None,
        "note": c.note if c else None,
        "recurrence": t.recurrence,
    }


CHECKIN_EXAMPLE = {
    "checkin_id": "9c1e2f00-0000-4000-8000-000000000020",
    "caregiver_id": "6b1f8a2e-0000-4000-8000-000000000003",
    "patient_id": "6b1f8a2e-0000-4000-8000-000000000002",
    "check_in_at": "2026-11-05T11:02:00Z",
    "check_out_at": None,
    "notes": "Llegué antes por control médico",
    "is_open": True,
    "elapsed_minutes": 0,
}


@router.post(
    "/caregivers/check-in",
    status_code=201,
    summary="Registrar entrada de turno",
    description="La cuidadora registra el inicio de su turno con el paciente. La cuidadora se toma del token. "
    "Responde 409 si ya tiene un turno abierto con ese paciente.",
    responses={
        201: {"content": {"application/json": {"example": CHECKIN_EXAMPLE}}},
        403: {"description": "Solo la cuidadora o el familiar administrador."},
        404: {"description": "El paciente no existe."},
        409: {"description": "Ya hay un turno abierto (CHECKIN_ALREADY_OPEN)."},
    },
)
async def caregiver_check_in(body: CheckinCreateIn, user: CurrentUser, session: DbSession) -> dict:
    patient = await _require_task_editor(session, user, body.patient_id)
    if await shifts.open_checkin(session, user.id, body.patient_id) is not None:
        raise ApiError(409, "CHECKIN_ALREADY_OPEN", "Ya tienes un turno abierto con este paciente.")
    checkin = await shifts.start_shift(session, user.id, body.patient_id, body.notes)
    await notify_shift(session, patient, user, starting=True)
    return shifts.checkin_out(checkin)


@router.post(
    "/caregivers/check-out",
    summary="Registrar salida de turno",
    responses={409: {"description": "No hay un turno abierto (NO_OPEN_CHECKIN)."}},
)
async def caregiver_check_out(body: CheckinCreateIn, user: CurrentUser, session: DbSession) -> dict:
    patient = await _require_task_editor(session, user, body.patient_id)
    checkin = await shifts.open_checkin(session, user.id, body.patient_id)
    if checkin is None:
        raise ApiError(409, "NO_OPEN_CHECKIN", "No tienes un turno abierto con este paciente.")
    out = shifts.checkin_out(shifts.end_shift(checkin, body.notes))
    await notify_shift(session, patient, user, starting=False)
    return out


@router.get(
    "/patients/{patient_id}/daily-tasks",
    summary="Tareas diarias del paciente",
    description="Tareas desde `date` (por defecto hoy, en la zona horaria del paciente) durante `days` días "
    "(1 a 14), ordenadas por día y hora, con su estado: pending, completed o skipped. Se puede filtrar por "
    "`category` (por ejemplo appointment para las citas médicas). Cualquier miembro del círculo de cuidado "
    "puede consultarlas.",
)
async def list_daily_tasks(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    date: date | None = None,
    days: int = Query(default=1, ge=1, le=14),
    category: str | None = None,
) -> dict:
    patient, _ = await load_member(session, user, patient_id)
    first = date or local_today(patient.timezone)
    items = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        rows = await _task_rows(session, patient_id, day)
        if category:
            rows = [r for r in rows if r[0].category == category]
        rows.sort(key=lambda r: (r[0].time_of_day is None, r[0].time_of_day or datetime.min.time(), r[0].title))
        items += [daily_task_out(t, c, day) for t, c in rows]
    return {"date": first.isoformat(), "days": days, "items": items}


@router.patch(
    "/daily-tasks/{task_id}",
    summary="Actualizar estado de una tarea diaria",
    description="Marca la tarea como completed, skipped (con motivo obligatorio) o pending para un día "
    "(por defecto hoy). Solo la cuidadora o el familiar administrador; el resto recibe 403.",
    responses={
        400: {"description": "Falta el motivo al omitir (SKIP_REASON_REQUIRED)."},
        403: {"description": "Solo la cuidadora o el familiar administrador."},
        404: {"description": "La tarea no existe."},
    },
)
async def patch_daily_task(task_id: uuid.UUID, body: DailyTaskPatchIn, user: CurrentUser, session: DbSession) -> dict:
    task = await session.get(CareTask, task_id)
    if task is None or task.archived_at is not None:
        raise not_found()
    patient = await _require_task_editor(session, user, task.patient_id)
    if body.status == "skipped" and not (body.note or "").strip():
        raise ApiError(400, "SKIP_REASON_REQUIRED", "Indica el motivo para omitir la tarea.")
    day = body.day or local_today(patient.timezone)
    completion = await session.get(CareTaskCompletion, (task.id, day))
    before = completion.status if completion is not None else "pending"
    status = FROM_DAILY_STATUS[body.status]
    if status == "pending":
        if completion is not None:
            await session.delete(completion)
        completion = None
    else:
        if completion is None:
            completion = CareTaskCompletion(task_id=task.id, task_date=day, status=status)
            session.add(completion)
        completion.status = status
        completion.note = body.note
        completion.done_by = user.id
        completion.done_at = now_utc()
    _mark(task, status, user.id)
    await session.flush()
    if status != before:
        await notify_task(session, patient, user, task, status, body.note)
    return daily_task_out(task, completion, day)


@router.get("/caregiver/today", summary="Check-in del día (pantalla principal)")
async def today(user: CurrentUser, session: DbSession) -> dict:
    member = await session.scalar(
        select(PatientMember)
        .where(PatientMember.user_id == user.id, PatientMember.role == CAREGIVER)
        .order_by(PatientMember.joined_at.desc())
        .limit(1)
    )
    if member is None:
        raise forbidden()
    patient = await session.get(Patient, member.patient_id)
    day = local_today(patient.timezone)
    await mark_overdue(session, patient.id)
    status, count, reason = await quick_status(session, patient)
    tasks = await tasks_for(session, patient, day)
    start, end = local_day_bounds(day, patient.timezone)
    doses = (
        await session.execute(
            select(ScheduledDose, Medication)
            .join(Medication, Medication.id == ScheduledDose.medication_id)
            .where(Medication.patient_id == patient.id, ScheduledDose.scheduled_at.between(start, end))
            .order_by(ScheduledDose.scheduled_at)
        )
    ).all()
    now = now_utc()
    pending = [(d, m) for d, m in doses if d.status in ("pending", "postponed")]
    nxt = next(((d, m) for d, m in pending if d.scheduled_at >= now), pending[0] if pending else None)
    handover = await session.scalar(
        select(HandoverNote).where(HandoverNote.patient_id == patient.id).order_by(HandoverNote.created_at.desc()).limit(1)
    )
    alerts = (
        await session.scalars(
            select(Alert).where(Alert.patient_id == patient.id, Alert.status == "active").order_by(Alert.created_at.desc())
        )
    ).all()
    open_checkin = await shifts.open_checkin(session, user.id, patient.id)
    observations_today = await session.scalar(
        select(func.count())
        .select_from(Observation)
        .where(
            Observation.patient_id == patient.id,
            Observation.deleted_at.is_(None),
            Observation.created_at.between(start, end),
        )
    )
    taken = sum(1 for d, _ in doses if d.status == "taken")
    missed = sum(1 for d, _ in doses if d.status == "missed")
    return {
        # Compatibilidad con la app actual: sin estos campos la app no sabía el paciente
        # (armaba /patients//checkin -> 405) ni si el turno estaba abierto.
        "patient_id": uid(patient.id),
        "patient_name": patient.full_name,
        "shift_status": "checked_in" if open_checkin else "checked_out",
        # Turnos de 8 h: mañana 08-16 y tarde 16-24 (hora local del paciente).
        "current_shift": shifts.shift_for(now_utc(), patient.timezone),
        "pending_tasks": [t for t in tasks if t["status"] == "pending"],
        "observations_count": observations_today or 0,
        "alerts_count": len(alerts),
        "adherence_pct": round(100 * taken / (taken + missed), 1) if taken + missed else None,
        "patient": {
            "patient_id": uid(patient.id), "full_name": patient.full_name, "photo_url": patient.photo_url,
            "role": CAREGIVER, "wellbeing_status": status, "active_alerts_count": count, "top_reason": reason,
        },
        "wellbeing_status": status,
        "next_dose": dose_out(*nxt) if nxt else None,
        "tasks": tasks,
        "pending_doses": len(pending),
        "last_handover": {"note_id": uid(handover.id), "text": handover.text, "created_at": dt(handover.created_at)} if handover else None,
        "active_alerts": [alert_out(a, patient.full_name) for a in alerts],
        "active_checkin": shifts.checkin_out(open_checkin) if open_checkin else None,
    }


@router.get("/patients/{patient_id}/tasks", summary="Listar tareas del día")
async def list_tasks(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, date: date | None = None) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, FAMILY})
    return {"items": await tasks_for(session, patient, date or local_today(patient.timezone))}


@router.post("/patients/{patient_id}/tasks", status_code=201, summary="Crear tarea")
async def create_task(patient_id: uuid.UUID, body: TaskIn, user: CurrentUser, session: DbSession) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, FAMILY})
    zone = tz(patient.timezone)
    local = body.scheduled_at.astimezone(zone) if body.scheduled_at else None
    day = local.date() if local else local_today(patient.timezone)
    task = CareTask(
        patient_id=patient_id, category=body.category, title=body.title, start_date=day,
        time_of_day=local.time().replace(second=0, microsecond=0) if local else None,
        recurrence=body.recurrence, created_by=user.id, created_at=now_utc(),
    )
    session.add(task)
    await session.flush()
    when = local.strftime("%d-%m %H:%M") if local else day.strftime("%d-%m")
    await notify_family(
        session, patient, user, kind="task_created", title="Nueva tarea",
        detail=f"{task.title} ({when}).", data={"task_id": task.id},
    )
    return task_out(task, None, day, patient.timezone)


@router.delete("/tasks/{task_id}", status_code=204, summary="Quitar una tarea (p. ej. una comida del horario)")
async def delete_task(task_id: uuid.UUID, user: CurrentUser, session: DbSession) -> Response:
    task = await session.get(CareTask, task_id)
    if task is None or task.archived_at is not None:
        raise not_found()
    # La cuidadora y la familia arman el plan; la tarea se archiva (su historial se conserva).
    await load_member(session, user, task.patient_id, {CAREGIVER, FAMILY})
    task.archived_at = now_utc()
    return Response(status_code=204)


@router.post("/tasks/{task_id}/status", summary="Marcar tarea")
async def set_task_status(task_id: uuid.UUID, body: TaskStatusIn, user: CurrentUser, session: DbSession) -> dict:
    task = await session.get(CareTask, task_id)
    if task is None:
        # Las tareas de medicación son las dosis del plan: se registran como dosis.
        dose = await session.get(ScheduledDose, task_id)
        if dose is None:
            raise not_found()
        med = await session.get(Medication, dose.medication_id)
        patient, _ = await load_member(session, user, med.patient_id, {CAREGIVER}, demo_family=True)
        before = dose.status
        if body.status == "done":
            dose.status, dose.reason = "taken", None
        elif body.status == "skipped":
            dose.status, dose.reason = "missed", body.note or "Omitida por la cuidadora."
        else:
            dose.status, dose.reason = "pending", None
        dose.logged_by = user.id if body.status != "pending" else None
        dose.logged_at = now_utc() if body.status != "pending" else None
        if dose.status != before:
            # Igual que en /doses/{id}/log: la omitida es alerta y la administrada, aviso.
            if dose.status == "missed":
                await alert_missed_dose(session, patient, med, dose)
            else:
                await notify_dose(session, patient, user, med, dose)
        return {"task_id": uid(dose.id), **dose_task_out(dose, med)}

    patient, _ = await load_member(session, user, task.patient_id, {CAREGIVER}, demo_family=True)
    day = local_today(patient.timezone)
    completion = await session.get(CareTaskCompletion, (task.id, day))
    before = completion.status if completion is not None else "pending"
    if body.status == "pending":
        if completion is not None:
            await session.delete(completion)
        completion = None
    else:
        if completion is None:
            completion = CareTaskCompletion(task_id=task.id, task_date=day, status=body.status)
            session.add(completion)
        completion.status = body.status
        completion.note = body.note
        completion.done_by = user.id
        completion.done_at = now_utc()
    _mark(task, body.status, user.id)
    await session.flush()
    if body.status != before:
        await notify_task(session, patient, user, task, body.status, body.note)
    return task_out(task, completion, day, patient.timezone)


def profile_out(p: CaregiverProfile, rating: tuple[float | None, int] = (None, 0)) -> dict:
    return {
        "profile_id": uid(p.id),
        "headline": p.headline,
        "bio": p.bio,
        "years_experience": p.years_experience,
        "specialties": p.specialties,
        "languages": p.languages,
        "zones": p.zones,
        "certifications": p.certifications,
        "rating_avg": rating[0],
        "reviews_count": rating[1],
        "is_listed": p.is_listed,
        "is_featured": p.is_featured,
        "contact_channel": p.contact_channel,
        "contact_value": p.contact_value,
    }


async def _profile(session, user: User) -> CaregiverProfile:
    p = await session.scalar(select(CaregiverProfile).where(CaregiverProfile.user_id == user.id))
    if p is None:
        # Las listas se inicializan vacías para no cargarlas de forma diferida después del flush.
        p = CaregiverProfile(
            user_id=user.id, contact_value=user.phone or user.email,
            specialties=[], languages=[], zones=[], certifications=[],
        )
        session.add(p)
        await session.flush()
    return p


@router.get("/caregiver/profile", summary="Mi perfil profesional")
async def get_profile(user: CurrentUser, session: DbSession) -> dict:
    await _require_caregiver(session, user)
    p = await _profile(session, user)
    return profile_out(p, await rating_for(session, p.id))


@router.put("/caregiver/profile", summary="Actualizar perfil profesional")
async def put_profile(body: ProfileIn, user: CurrentUser, session: DbSession) -> dict:
    p = await _profile(session, user)
    data = body.model_dump(exclude_unset=True)
    if "certifications" in data and data["certifications"] is not None:
        data["certifications"] = [dict(c) for c in data["certifications"]]
    for field, value in data.items():
        if value is None and field in ("specialties", "languages", "zones", "certifications", "is_listed", "contact_channel"):
            continue
        setattr(p, field, value)
    p.is_featured = (await subscription(session, user.id)).plan == "premium" and p.is_listed
    await session.flush()
    return profile_out(p, await rating_for(session, p.id))


def plan_out(sub: CaregiverSubscription) -> dict:
    return {"plan": sub.plan, "valid_until": dt(sub.valid_until), "benefits": BENEFITS}


@router.get("/caregiver/plan", summary="Mi plan (gratis/premium)")
async def get_plan(user: CurrentUser, session: DbSession) -> dict:
    await _require_caregiver(session, user)
    return plan_out(await subscription(session, user.id))


@router.post("/caregiver/plan/upgrade", summary="Activar premium")
async def upgrade(user: CurrentUser, session: DbSession, body: UpgradeIn | None = None) -> dict:
    await _require_caregiver(session, user)
    body = body or UpgradeIn()
    sub = await subscription(session, user.id)
    if sub.plan == "premium":
        raise ApiError(409, "ALREADY_PREMIUM", "Ya tienes un plan premium activo.")
    # Validación de recibos con Google Play / App Store pendiente de credenciales de tienda.
    # Fuera de producción se acepta como compra de prueba (sandbox), igual que la app.
    if get_settings().app_env == "prod":
        raise ApiError(400, "INVALID_PURCHASE", "No pudimos validar la compra. Revisa tu método de pago e intenta de nuevo.")
    sub.plan = "premium"
    sub.store = body.store
    sub.purchase_token = body.purchase_token or "sandbox"
    sub.valid_until = now_utc() + timedelta(days=30)
    profile = await session.scalar(select(CaregiverProfile).where(CaregiverProfile.user_id == user.id))
    if profile and profile.is_listed:
        profile.is_featured = True
    return {"plan": sub.plan, "valid_until": dt(sub.valid_until), "benefits": BENEFITS}


@router.get("/jobs", summary="Ofertas de trabajo (Premium)")
async def jobs(user: CurrentUser, session: DbSession, zone: str | None = None, page: int = 1, page_size: int = 20) -> dict:
    await _require_caregiver(session, user)
    if (await subscription(session, user.id)).plan != "premium":
        raise ApiError(402, "PREMIUM_REQUIRED", "Las ofertas de trabajo son una función Premium. Mejora tu plan para verlas.")
    page, page_size, offset = page_params(page, page_size)
    filters = [JobOffer.is_active.is_(True)]
    if zone:
        filters.append(JobOffer.zone.ilike(f"%{zone}%"))
    total = await session.scalar(select(func.count()).select_from(JobOffer).where(*filters))
    rows = (
        await session.scalars(select(JobOffer).where(*filters).order_by(JobOffer.published_at.desc()).offset(offset).limit(page_size))
    ).all()
    return {
        "items": [
            {
                "job_id": uid(j.id), "title": j.title, "description": j.description, "zone": j.zone,
                "schedule": j.schedule, "pay_range": j.pay_range, "contact_info": j.contact_info,
                "published_at": dt(j.published_at),
            }
            for j in rows
        ],
        "total": total,
    }


@router.get("/caregiver/reports", summary="Historial y reportes extendidos (Premium)")
async def reports(
    user: CurrentUser,
    session: DbSession,
    date_from: date | None = None,
    date_to: date | None = None,
    format: Literal["json", "pdf"] = "json",
) -> dict:
    await _require_caregiver(session, user)
    today = date.today()
    d_to = date_to or today
    d_from = date_from or (d_to - timedelta(days=29))
    premium = (await subscription(session, user.id)).plan == "premium"
    if not premium and ((today - d_from).days > 30 or format == "pdf"):
        raise ApiError(402, "PREMIUM_REQUIRED", "Los reportes extendidos son una función Premium.")
    if format == "pdf":
        raise ApiError(501, "NOT_IMPLEMENTED", "La exportación a PDF todavía no está disponible.")
    start = datetime.combine(d_from, datetime.min.time()).astimezone()
    end = datetime.combine(d_to + timedelta(days=1), datetime.min.time()).astimezone()

    doses = (
        await session.scalars(
            select(ScheduledDose).where(ScheduledDose.logged_by == user.id, ScheduledDose.logged_at.between(start, end))
        )
    ).all()
    given = sum(1 for d in doses if d.status == "taken")
    missed = sum(1 for d in doses if d.status == "missed")
    obs = (await session.scalars(select(Observation).where(Observation.author_id == user.id, Observation.created_at.between(start, end)))).all()
    tasks = (
        await session.scalars(
            select(CareTaskCompletion).where(
                CareTaskCompletion.done_by == user.id, CareTaskCompletion.status == "done",
                CareTaskCompletion.done_at.between(start, end),
            )
        )
    ).all()
    incidents = await session.scalar(
        select(func.count()).select_from(Incident).where(Incident.author_id == user.id, Incident.created_at.between(start, end))
    )
    daily: dict[date, dict] = {}
    day = d_from
    while day <= d_to:
        daily[day] = {"date": day.isoformat(), "doses_given": 0, "observations": 0, "tasks_done": 0}
        day += timedelta(days=1)
    for d in doses:
        if d.status == "taken" and d.logged_at.date() in daily:
            daily[d.logged_at.date()]["doses_given"] += 1
    for o in obs:
        if o.created_at.date() in daily:
            daily[o.created_at.date()]["observations"] += 1
    for t in tasks:
        if t.done_at.date() in daily:
            daily[t.done_at.date()]["tasks_done"] += 1
    return {
        "stats": {
            "doses_given": given,
            "adherence_pct": round(100 * given / (given + missed), 1) if given + missed else 0.0,
            "observations": len(obs),
            "tasks_done": len(tasks),
            "incidents": incidents or 0,
        },
        "daily": list(daily.values()),
        "pdf_url": None,
    }
