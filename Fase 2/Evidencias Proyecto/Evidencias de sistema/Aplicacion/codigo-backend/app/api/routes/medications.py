"""Sección 6 — Medicamentos y adherencia."""

import re
import uuid
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, File, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.api.deps import CAREGIVER, DOCTOR, ELDER, FAMILY, CurrentUser, DbSession, load_member
from app.core.errors import ApiError, forbidden, not_found
from app.core.timeutil import local_day_bounds, local_today, now_utc, tz, uid
from app.models import Document, Medication, Patient, ScheduledDose, Upload
from app.services import ocr, storage
from app.services.doses import (
    GENERATION_DAYS,
    alert_missed_dose,
    dose_out,
    ensure_doses,
    ensure_patient_doses_for,
    mark_overdue,
    medication_out,
    regenerate_future,
)
from app.services.family import notify_dose, notify_family

router = APIRouter(tags=["Medicamentos y adherencia"])

# Los cambios del plan (remedio nuevo, modificado o eliminado) llegan a la familia y a la
# cuidadora, menos a quien hizo el cambio: así quien da los remedios se entera.
PLAN_CHANGE_ROLES = (FAMILY, CAREGIVER)
# El adulto mayor puede marcar una toma como tomada desde un rato antes de su hora.
ELDER_EARLY_MARGIN = timedelta(minutes=60)

HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$")


def _norm_times(values: list[str]) -> list[str]:
    out = []
    for v in values:
        v = v.strip()
        if not HHMM.match(v):
            raise ValueError(f"Horario inválido: {v} (usa HH:MM)")
        out.append(v[:5])
    return sorted(set(out))


class MedicationIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    dose: str = Field(min_length=1, max_length=60)
    instructions: str | None = None
    times: list[str] | None = Field(default=None, description="Horarios HH:MM, hora local del paciente (1–8)")
    days_of_week: list[int] | None = Field(default=None, description="0 = lunes ... 6 = domingo")
    start_date: date | None = None
    end_date: date | None = None
    grace_window_min: int = Field(default=60, ge=5, le=240)
    # Compatibilidad con la app actual
    schedule: list[str] | None = None
    unit: str | None = Field(default=None, max_length=30)
    form: str | None = Field(default=None, max_length=40)

    @field_validator("days_of_week")
    @classmethod
    def _days(cls, v):
        if v is not None and any(d < 0 or d > 6 for d in v):
            raise ValueError("Los días deben estar entre 0 y 6")
        return v


class MedicationPatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    dose: str | None = Field(default=None, min_length=1, max_length=60)
    instructions: str | None = None
    times: list[str] | None = None
    days_of_week: list[int] | None = None
    start_date: date | None = None
    end_date: date | None = None
    grace_window_min: int | None = Field(default=None, ge=5, le=240)
    schedule: list[str] | None = None
    unit: str | None = None
    form: str | None = None


class DoseLogIn(BaseModel):
    status: Literal["taken", "postponed", "missed", "skipped"]
    postponed_until: datetime | None = None
    reason: str | None = Field(default=None, max_length=500)
    note: str | None = Field(default=None, max_length=500, description="Alias de reason usado por la app")


def _validate_times(times: list[str] | None) -> list[str]:
    if not times:
        raise ApiError(422, "VALIDATION_ERROR", "Hay datos inválidos en la solicitud. Revisa los campos marcados.",
                       [{"field": "times", "message": "Indica entre 1 y 8 horarios", "type": "missing"}])
    try:
        times = _norm_times(times)
    except ValueError as exc:
        raise ApiError(422, "VALIDATION_ERROR", "Hay datos inválidos en la solicitud. Revisa los campos marcados.",
                       [{"field": "times", "message": str(exc), "type": "value_error"}]) from exc
    if not 1 <= len(times) <= 8:
        raise ApiError(422, "VALIDATION_ERROR", "Hay datos inválidos en la solicitud. Revisa los campos marcados.",
                       [{"field": "times", "message": "Indica entre 1 y 8 horarios", "type": "value_error"}])
    return times


@router.post("/patients/{patient_id}/medications", status_code=201, summary="Crear medicamento del plan")
async def create_medication(patient_id: uuid.UUID, body: MedicationIn, user: CurrentUser, session: DbSession) -> dict:
    patient, member = await load_member(session, user, patient_id, {CAREGIVER, DOCTOR, FAMILY})
    times = _validate_times(body.times or body.schedule)
    start = body.start_date or local_today(patient.timezone)
    if body.end_date and body.end_date < start:
        raise ApiError(400, "INVALID_DATE_RANGE", "La fecha de fin no puede ser anterior a la de inicio.")
    dose_text = body.dose
    if body.unit and body.unit.lower() not in dose_text.lower():
        dose_text = f"{body.dose} {body.unit}"
    med = Medication(
        patient_id=patient_id,
        name=body.name.strip(),
        dose=dose_text,
        form=body.form,
        instructions=body.instructions,
        times=times,
        days_of_week=sorted(set(body.days_of_week)) if body.days_of_week else None,
        start_date=start,
        end_date=body.end_date,
        grace_window_min=body.grace_window_min,
        prescribed_by=user.id if member.role == DOCTOR else None,
        created_by=user.id,
    )
    session.add(med)
    await session.flush()
    await session.refresh(med)
    today = local_today(patient.timezone)
    await ensure_doses(session, med, patient.timezone, max(start, today), today + timedelta(days=GENERATION_DAYS))
    await notify_family(
        session, patient, user, kind="medication", title="Nuevo remedio en el plan",
        detail=f"agregó {med.name} ({med.dose}) a las {', '.join(med.times)}.",
        data={"medication_id": med.id, "change": "created"},
        roles=PLAN_CHANGE_ROLES,
    )
    return medication_out(med)


@router.get("/patients/{patient_id}/medications", summary="Listar plan de medicamentos")
async def list_medications(
    patient_id: uuid.UUID, user: CurrentUser, session: DbSession, request: Request, active_only: bool = True
) -> dict:
    await load_member(session, user, patient_id, request=request)
    stmt = select(Medication).where(Medication.patient_id == patient_id).order_by(Medication.created_at)
    meds = (await session.scalars(stmt)).all()
    items = [medication_out(m) for m in meds]
    if active_only:
        items = [i for i in items if i["is_active"]]
    return {"items": items}


async def _get_med(session, patient_id: uuid.UUID, medication_id: uuid.UUID) -> Medication:
    med = await session.get(Medication, medication_id)
    if med is None or med.patient_id != patient_id:
        raise not_found()
    return med


@router.patch("/patients/{patient_id}/medications/{medication_id}", summary="Actualizar medicamento")
async def patch_medication(
    patient_id: uuid.UUID, medication_id: uuid.UUID, body: MedicationPatch, user: CurrentUser, session: DbSession
) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, DOCTOR, FAMILY})
    med = await _get_med(session, patient_id, medication_id)
    data = body.model_dump(exclude_unset=True)
    new_times = data.pop("times", None) or data.pop("schedule", None)
    data.pop("schedule", None)
    unit = data.pop("unit", None)
    if unit and data.get("dose") and unit.lower() not in data["dose"].lower():
        data["dose"] = f"{data['dose']} {unit}"
    if new_times is not None:
        med.times = _validate_times(new_times)
    for field, value in data.items():
        if value is None and field in ("name", "dose", "start_date", "grace_window_min"):
            continue
        if field == "days_of_week" and value is not None:
            if any(d < 0 or d > 6 for d in value):
                raise ApiError(422, "VALIDATION_ERROR", "Hay datos inválidos en la solicitud. Revisa los campos marcados.")
            value = sorted(set(value))
        setattr(med, field, value)
    if med.end_date and med.end_date < med.start_date:
        raise ApiError(400, "INVALID_DATE_RANGE", "La fecha de fin no puede ser anterior a la de inicio.")
    med.updated_at = now_utc()
    await session.flush()
    await regenerate_future(session, med, patient.timezone)
    await session.refresh(med)
    await notify_family(
        session, patient, user, kind="medication", title="Remedio modificado",
        detail=f"cambió {med.name}: {med.dose} a las {', '.join(med.times)}.",
        data={"medication_id": med.id, "change": "updated"},
        roles=PLAN_CHANGE_ROLES,
    )
    return medication_out(med)


@router.delete("/patients/{patient_id}/medications/{medication_id}", status_code=204, summary="Descontinuar medicamento")
async def discontinue_medication(
    patient_id: uuid.UUID, medication_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> Response:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, DOCTOR, FAMILY})
    med = await _get_med(session, patient_id, medication_id)
    if med.discontinued_at is None:
        await notify_family(
            session, patient, user, kind="medication", title="Remedio suspendido",
            detail=f"suspendió {med.name} ({med.dose}).",
            data={"medication_id": med.id, "change": "discontinued"},
            roles=PLAN_CHANGE_ROLES,
        )
        med.discontinued_at = now_utc()
        from sqlalchemy import delete

        await session.execute(
            delete(ScheduledDose).where(
                ScheduledDose.medication_id == med.id,
                ScheduledDose.scheduled_at > now_utc(),
                ScheduledDose.status == "pending",
            )
        )
    return Response(status_code=204)


@router.get(
    "/patients/{patient_id}/doses",
    summary="Dosis del día / agenda de tomas",
    description="Tomas desde `date` (por defecto hoy) durante `days` días (1 a 14). Con days=7 se obtiene la "
    "semana completa para la agenda del adulto mayor.",
)
async def list_doses(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    request: Request,
    date: date | None = None,
    days: int = Query(default=1, ge=1, le=14),
) -> dict:
    patient, _ = await load_member(session, user, patient_id, request=request)
    day = date or local_today(patient.timezone)
    for offset in range(days):
        await ensure_patient_doses_for(session, patient, day + timedelta(days=offset))
    await mark_overdue(session, patient_id)
    start, _ = local_day_bounds(day, patient.timezone)
    _, end = local_day_bounds(day + timedelta(days=days - 1), patient.timezone)
    rows = (
        await session.execute(
            select(ScheduledDose, Medication)
            .join(Medication, Medication.id == ScheduledDose.medication_id)
            .where(Medication.patient_id == patient_id, ScheduledDose.scheduled_at.between(start, end))
            .order_by(ScheduledDose.scheduled_at)
        )
    ).all()
    items = [dose_out(d, m) for d, m in rows]
    now = now_utc()
    nxt = next((dose_out(d, m) for d, m in rows if d.status in ("pending", "postponed") and d.scheduled_at >= now), None)
    if nxt is None:
        nxt = next((dose_out(d, m) for d, m in rows if d.status in ("pending", "postponed")), None)
    return {"items": items, "next_dose": nxt}


@router.post("/doses/{dose_id}/log", summary="Registrar administración de dosis")
async def log_dose(dose_id: uuid.UUID, body: DoseLogIn, user: CurrentUser, session: DbSession) -> dict:
    dose = await session.get(ScheduledDose, dose_id)
    if dose is None:
        raise not_found()
    med = await session.get(Medication, dose.medication_id)
    patient, member = await load_member(session, user, med.patient_id, {CAREGIVER, ELDER}, demo_family=True)
    by_elder = member.role == ELDER
    if dose.status in ("taken", "missed") and dose.logged_at is not None:
        raise ApiError(409, "DOSE_ALREADY_LOGGED", "Esta dosis ya fue registrada.")
    if by_elder:
        # El adulto mayor solo avisa que ya se lo tomó (posponer u omitir es de la cuidadora),
        # y solo tomas de hoy que ya tocan: así no marca por error una de mañana.
        if body.status != "taken":
            raise forbidden()
        if dose.scheduled_at > now_utc() + ELDER_EARLY_MARGIN:
            raise ApiError(400, "DOSE_NOT_DUE", "Esta toma todavía no te toca.")

    status = body.status
    reason = body.reason or body.note
    if status == "skipped":  # valor de la app actual: omitida a propósito
        status = "missed"
        reason = reason or "Omitida por la cuidadora."
    if status == "missed" and not reason:
        raise ApiError(400, "MISSING_REASON", "Debes indicar el motivo cuando la dosis se marca como omitida.")
    if status == "postponed":
        until = body.postponed_until
        base = dose.scheduled_at
        if until is None or until.tzinfo is None or until <= now_utc() or until > base + timedelta(hours=4):
            raise ApiError(400, "INVALID_POSTPONE_TIME", "La dosis solo puede posponerse hasta 4 horas.")
        dose.postponed_until = until

    dose.status = status
    dose.reason = reason
    dose.logged_by = user.id
    dose.logged_at = now_utc()

    alert_triggered = False
    if status == "missed":
        alert_triggered = await alert_missed_dose(session, patient, med, dose)
    else:
        await notify_dose(session, patient, user, med, dose, by_elder=by_elder)
    await session.flush()
    return {**dose_out(dose, med), "alert_triggered": alert_triggered}


@router.get("/patients/{patient_id}/adherence", summary="Métricas de adherencia")
async def adherence(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    date_from: date | None = None,
    date_to: date | None = None,
    from_: date | None = Query(default=None, alias="from", description="Alias de date_from usado por la app"),
    to: date | None = Query(default=None, description="Alias de date_to usado por la app"),
) -> dict:
    patient, _ = await load_member(session, user, patient_id)
    today = local_today(patient.timezone)
    d_to = date_to or to or today
    d_from = date_from or from_ or (d_to - timedelta(days=29))
    if d_to < d_from:
        raise ApiError(400, "INVALID_DATE_RANGE", "La fecha de fin no puede ser anterior a la de inicio.")
    await mark_overdue(session, patient_id)
    start, _ = local_day_bounds(d_from, patient.timezone)
    _, end = local_day_bounds(d_to, patient.timezone)
    rows = (
        await session.execute(
            select(ScheduledDose, Medication)
            .join(Medication, Medication.id == ScheduledDose.medication_id)
            .where(Medication.patient_id == patient_id, ScheduledDose.scheduled_at.between(start, end))
        )
    ).all()
    zone = tz(patient.timezone)
    taken = sum(1 for d, _ in rows if d.status == "taken")
    missed = sum(1 for d, _ in rows if d.status == "missed")
    pct = round(100 * taken / (taken + missed), 1) if taken + missed else 0.0

    by_med: dict[uuid.UUID, dict] = {}
    for d, m in rows:
        e = by_med.setdefault(m.id, {"medication_id": uid(m.id), "name": m.name, "taken": 0, "missed": 0})
        e["taken"] += d.status == "taken"
        e["missed"] += d.status == "missed"
    by_medication = []
    for e in by_med.values():
        total = e["taken"] + e["missed"]
        p = round(100 * e["taken"] / total, 1) if total else 0.0
        by_medication.append(
            {"medication_id": e["medication_id"], "name": e["name"], "adherence_pct": p,
             "medication_name": e["name"], "pct": p}
        )

    daily_map: dict[date, dict] = {}
    day = d_from
    while day <= d_to:
        daily_map[day] = {"date": day.isoformat(), "taken": 0, "missed": 0, "pending": 0}
        day += timedelta(days=1)
    for d, _ in rows:
        local_day = d.scheduled_at.astimezone(zone).date()
        if local_day in daily_map:
            key = "pending" if d.status in ("pending", "postponed") else d.status
            daily_map[local_day][key] += 1
    daily = list(daily_map.values())
    by_day = [
        {"date": x["date"], "pct": round(100 * x["taken"] / (x["taken"] + x["missed"]), 1) if x["taken"] + x["missed"] else 0.0}
        for x in daily
        if x["taken"] + x["missed"] + x["pending"] > 0
    ]
    return {
        "adherence_pct": pct,
        "taken": taken,
        "missed": missed,
        "by_medication": by_medication,
        "daily": daily,
        # Compatibilidad con la app actual
        "by_day": by_day,
    }


ALLOWED_SCAN = {"image/jpeg", "image/png", "application/pdf"}


@router.post("/patients/{patient_id}/prescriptions/scan", summary="Digitalizar receta (OCR)")
async def scan_prescription(
    patient_id: uuid.UUID, user: CurrentUser, session: DbSession, file: UploadFile = File(...)
) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, DOCTOR, FAMILY})
    if file.content_type not in ALLOWED_SCAN:
        raise ApiError(400, "UNSUPPORTED_FILE_TYPE", "Formato no soportado. Usa JPG, PNG o PDF.")
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise ApiError(413, "FILE_TOO_LARGE", "El archivo excede el máximo de 10 MB.")

    upload_id = uuid.uuid4()
    blob_path = f"documents/{patient_id}/{upload_id}/{file.filename or 'receta'}"
    await storage.put_bytes(blob_path, data, file.content_type)
    upload = Upload(
        id=upload_id, user_id=user.id, purpose="document", file_name=file.filename or "receta",
        blob_path=blob_path, content_type=file.content_type, size_bytes=len(data), status="uploaded",
        created_at=now_utc(),
    )
    session.add(upload)
    await session.flush()
    doc = Document(
        patient_id=patient_id, upload_id=upload_id, title="Receta escaneada", category="prescription",
        doc_date=local_today(patient.timezone), uploaded_by=user.id, created_at=now_utc(),
    )
    session.add(doc)
    await session.flush()

    suggestions = await ocr.extract_medications(data, file.content_type)
    if suggestions is None:
        raise ApiError(422, "OCR_FAILED", "No pudimos leer la receta. Intenta con una foto más nítida.")
    await notify_family(
        session, patient, user, kind="document", title="Receta escaneada",
        detail="agregó una receta al expediente.", data={"document_id": doc.id},
    )
    return {
        "document_id": uid(doc.id),
        "suggestions": suggestions,
        # Compatibilidad con la app actual
        "medications": [
            {"name": s["name"], "dose": s["dose"], "schedule": s["times"], "start_date": local_today(patient.timezone).isoformat()}
            for s in suggestions
        ],
    }


__all__ = ["Patient", "router"]
