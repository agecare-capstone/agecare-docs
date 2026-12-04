"""Sección 5 — Vitals y resumen del día (semáforo)."""

import uuid
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.api.deps import ALL_ROLES, CAREGIVER, DOCTOR, ELDER, FAMILY, CurrentUser, DbSession, load_member
from app.core.errors import ApiError, forbidden
from app.core.timeutil import dt, now_utc, tz, uid
from app.models import VitalReading, VitalThreshold, Wearable
from app.services import vitals as svc
from app.services.family import notify_family
from app.services.wellbeing import compute_summary, compute_wellbeing

router = APIRouter(tags=["Vitals y semáforo"])

VitalType = Literal[
    "heart_rate", "spo2", "sleep", "steps", "sedentary_min", "fall_event", "blood_pressure", "temperature", "glucose"
]


# vital_readings.value es NUMERIC(8,2): un valor más grande no cabe en la columna.
ReadingValue = Field(gt=-1_000_000, lt=1_000_000)


class ReadingIn(BaseModel):
    type: VitalType
    value: float = ReadingValue
    measured_at: datetime
    meta: dict | None = None


class BatchIn(BaseModel):
    readings: list[ReadingIn] = Field(min_length=1)
    battery_pct: int | None = Field(default=None, ge=0, le=100)


class ManualIn(BaseModel):
    type: Literal["blood_pressure", "temperature", "glucose", "heart_rate", "spo2"]
    value: float = ReadingValue
    value_secondary: float | None = Field(default=None, gt=-1_000_000, lt=1_000_000)
    measured_at: datetime | None = None
    note: str | None = Field(default=None, max_length=500)


class ThresholdIn(BaseModel):
    # Rango de advertencia: fuera de él se genera una alerta.
    min_value: float | None = None
    max_value: float | None = None
    # Rango crítico (DAC05-198): fuera de él la alerta es crítica. Debe contener al de advertencia.
    min_critical: float | None = None
    max_critical: float | None = None
    # Solo presión arterial: rango de la diastólica (DAC05-196).
    min_secondary: float | None = None
    max_secondary: float | None = None

    def range_error(self, type: str | None = None) -> ApiError | None:
        """Reglas del umbral (DAC05-199, DAC05-196, DAC05-198). Responde con los códigos del contrato (400), no con el 422 de Pydantic."""
        if self.min_value is None and self.max_value is None:
            return ApiError(400, "EMPTY_THRESHOLD", "Debes indicar al menos un valor mínimo o máximo.")
        pairs = (
            (self.min_value, self.max_value),
            (self.min_critical, self.max_critical),
            (self.min_secondary, self.max_secondary),
        )
        for lo, hi in pairs:
            if lo is not None and hi is not None and lo >= hi:
                return ApiError(400, "INVALID_THRESHOLD_RANGE", "El mínimo debe ser menor que el máximo.")
        low_inside = self.min_critical is not None and self.min_value is not None and self.min_critical > self.min_value
        high_inside = self.max_critical is not None and self.max_value is not None and self.max_critical < self.max_value
        if low_inside or high_inside:
            return ApiError(
                400, "INVALID_THRESHOLD_RANGE", "El rango crítico debe quedar por fuera del rango de advertencia."
            )
        main = (self.min_value, self.max_value, self.min_critical, self.max_critical)
        checks = (
            (main, svc.BIOLOGICAL_LIMITS.get(type or "")),
            ((self.min_secondary, self.max_secondary), svc.BIOLOGICAL_LIMITS_SECONDARY.get(type or "")),
        )
        for values, limits in checks:
            if limits is None:
                continue
            lo, hi = limits
            if any(v is not None and not lo <= v <= hi for v in values):
                return ApiError(
                    400, "THRESHOLD_OUT_OF_BIOLOGICAL_RANGE", f"Los valores deben estar entre {lo:g} y {hi:g}."
                )
        return None


class ThresholdItemIn(ThresholdIn):
    type: VitalType


class ThresholdsIn(BaseModel):
    items: list[ThresholdItemIn] = Field(min_length=1)

    @field_validator("items")
    @classmethod
    def one_per_type(cls, items: list[ThresholdItemIn]) -> list[ThresholdItemIn]:
        types = [i.type for i in items]
        if len(types) != len(set(types)):
            raise ValueError("Cada tipo de vital puede aparecer una sola vez.")
        return items


async def _load_threshold_editor(session: DbSession, user: CurrentUser, patient_id: uuid.UUID) -> None:
    """Escriben umbrales el médico y el familiar administrador (DAC05-197); el resto solo los lee."""
    _, member = await load_member(session, user, patient_id, {FAMILY, DOCTOR})
    if member.role == FAMILY and not member.is_owner:
        raise forbidden()


async def _upsert_threshold(
    session: DbSession, user: CurrentUser, patient_id: uuid.UUID, type: str, body: ThresholdIn
) -> VitalThreshold:
    t = await session.scalar(
        select(VitalThreshold).where(VitalThreshold.patient_id == patient_id, VitalThreshold.type == type)
    )
    if t is None:
        t = VitalThreshold(patient_id=patient_id, type=type)
        session.add(t)
    t.min_value, t.max_value = body.min_value, body.max_value
    if {"min_critical", "max_critical"} & body.model_fields_set:
        t.min_critical, t.max_critical = body.min_critical, body.max_critical
    else:
        # Sin críticos en la solicitud (la app anterior no los envía) se conservan, pero nunca dentro
        # del rango de advertencia: si quedan adentro, el crítico pasa a ser el nuevo límite.
        if t.min_critical is not None and t.min_value is not None and t.min_critical > t.min_value:
            t.min_critical = t.min_value
        if t.max_critical is not None and t.max_value is not None and t.max_critical < t.max_value:
            t.max_critical = t.max_value
    if type == "blood_pressure":
        t.min_secondary, t.max_secondary = body.min_secondary, body.max_secondary
    t.updated_by, t.updated_at = user.id, now_utc()
    return t


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=tz("UTC"))
    return value


@router.post("/patients/{patient_id}/vitals/batch", summary="Ingesta de lecturas del wearable (lote)")
async def ingest_batch(patient_id: uuid.UUID, body: BatchIn, user: CurrentUser, session: DbSession) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, ELDER, FAMILY})
    if len(body.readings) > 500:
        raise ApiError(400, "BATCH_TOO_LARGE", "El lote excede el máximo de 500 lecturas.")
    rows = [
        {
            "id": uuid.uuid4(),
            "patient_id": patient_id,
            "type": r.type,
            "value": r.value,
            "unit": svc.UNITS[r.type],
            "measured_at": _utc(r.measured_at),
            "source": "wearable",
            "meta": r.meta,
            "created_by": user.id,
        }
        for r in body.readings
    ]
    result = await session.execute(
        insert(VitalReading)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["patient_id", "vital_type", "measured_at", "source"])
        .returning(VitalReading.id, VitalReading.measured_at)
    )
    inserted_ids = {row[0] for row in result.all()}

    thresholds = await svc.thresholds_by_type(session, patient_id)
    alerts = 0
    for row in rows:
        if row["id"] in inserted_ids:
            reading = VitalReading(**row)
            if await svc.evaluate_reading(session, reading, thresholds, patient.full_name):
                alerts += 1

    # Actualiza el estado de sincronización del wearable activo.
    wearable = await session.scalar(
        select(Wearable).where(Wearable.patient_id == patient_id, Wearable.is_active.is_(True))
    )
    if wearable is not None:
        last = max(r["measured_at"] for r in rows)
        if wearable.last_sync_at is None or last > wearable.last_sync_at:
            wearable.last_sync_at = last
        if body.battery_pct is not None:
            wearable.battery_pct = body.battery_pct
        else:
            for r in body.readings:
                if r.meta and isinstance(r.meta.get("battery_pct"), int):
                    wearable.battery_pct = r.meta["battery_pct"]

    return {
        "accepted": len(inserted_ids),
        "duplicates": len(rows) - len(inserted_ids),
        "alerts_triggered": alerts,
    }


@router.post("/patients/{patient_id}/vitals/manual", status_code=201, summary="Registrar vital manual")
async def ingest_manual(patient_id: uuid.UUID, body: ManualIn, user: CurrentUser, session: DbSession) -> dict:
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER}, demo_family=True)
    reading = VitalReading(
        id=uuid.uuid4(),
        patient_id=patient_id,
        type=body.type,
        value=body.value,
        value_secondary=body.value_secondary,
        unit=svc.UNITS[body.type],
        measured_at=_utc(body.measured_at) if body.measured_at else now_utc(),
        source="manual",
        note=body.note,
        created_by=user.id,
    )
    session.add(reading)
    await session.flush()
    thresholds = await svc.thresholds_by_type(session, patient_id)
    triggered = await svc.evaluate_reading(session, reading, thresholds, patient.full_name)
    if not triggered:
        # Fuera de rango ya avisa como alerta; en rango, la familia igual ve la medición.
        label = svc.LABELS.get(reading.type, reading.type)
        shown = f"{reading.value:g}" if reading.value_secondary is None else f"{reading.value:g}/{reading.value_secondary:g}"
        detail = f"midió {label.lower()}: {shown} {reading.unit}.".replace(" .", ".")
        if reading.note:
            detail += f" {reading.note}"
        await notify_family(
            session, patient, user, kind="vital_manual", title="Medición registrada", detail=detail,
            data={"reading_id": reading.id, "vital_type": reading.type},
        )
    return {"reading_id": uid(reading.id), "alert_triggered": triggered}


GRANULARITY = {"hour": "hour", "day": "day", "week": "week"}


@router.get("/patients/{patient_id}/vitals", summary="Consultar vitals (series y tendencias)")
async def series(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    request: Request,
    type: VitalType,
    date_from: date,
    date_to: date,
    granularity: Literal["raw", "hour", "day", "week"] = "day",
) -> dict:
    patient, _ = await load_member(session, user, patient_id, ALL_ROLES, request=request)
    if (date_to - date_from).days > 92 or date_to < date_from:
        raise ApiError(400, "RANGE_TOO_WIDE", "El rango solicitado excede el máximo de 92 días.")
    zone = tz(patient.timezone)
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=zone)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=zone)
    agg = "SUM" if type in ("steps", "sedentary_min", "fall_event") else "AVG"

    if granularity == "raw":
        rows = await session.execute(
            select(VitalReading.measured_at, VitalReading.value)
            .where(
                VitalReading.patient_id == patient_id,
                VitalReading.type == type,
                VitalReading.measured_at >= start,
                VitalReading.measured_at < end,
            )
            .order_by(VitalReading.measured_at)
            .limit(5000)
        )
        points = [{"ts": dt(ts), "value": v, "min": None, "max": None} for ts, v in rows.all()]
    else:
        rows = await session.execute(
            text(
                f"""
                SELECT date_trunc(:g, measured_at AT TIME ZONE :tz) AS bucket,
                       {agg}(value) AS value, MIN(value) AS vmin, MAX(value) AS vmax
                FROM vital_readings
                WHERE patient_id = :pid AND vital_type = :type AND measured_at >= :start AND measured_at < :end
                GROUP BY bucket ORDER BY bucket
                """
            ),
            {"g": GRANULARITY[granularity], "tz": patient.timezone, "pid": patient_id, "type": type,
             "start": start, "end": end},
        )
        points = [
            {
                "ts": dt(bucket.replace(tzinfo=zone)),
                "value": round(float(value), 2),
                "min": float(vmin),
                "max": float(vmax),
            }
            for bucket, value, vmin, vmax in rows.all()
        ]
    threshold = await session.scalar(
        select(VitalThreshold).where(VitalThreshold.patient_id == patient_id, VitalThreshold.type == type)
    )
    return {
        "type": type,
        "unit": svc.UNITS[type],
        "points": points,
        "threshold": svc.threshold_out(threshold) if threshold else None,
    }


@router.get("/patients/{patient_id}/vitals/latest", summary="Últimos valores de vitals")
async def latest(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, request: Request) -> dict:
    await load_member(session, user, patient_id, request=request)
    thresholds = await svc.thresholds_by_type(session, patient_id)
    readings = await svc.latest_by_type(session, patient_id)
    return {"items": [svc.latest_out(r, thresholds) for r in readings]}


@router.get("/patients/{patient_id}/vitals/thresholds", summary="Consultar umbrales de alerta")
async def get_thresholds(patient_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id)
    rows = await session.scalars(
        select(VitalThreshold).where(VitalThreshold.patient_id == patient_id).order_by(VitalThreshold.type)
    )
    return {"items": [svc.threshold_out(t) for t in rows.all()]}


@router.put("/patients/{patient_id}/vitals/thresholds/{type}", summary="Configurar umbral de un vital")
async def put_threshold(
    patient_id: uuid.UUID, type: VitalType, body: ThresholdIn, user: CurrentUser, session: DbSession
) -> dict:
    await _load_threshold_editor(session, user, patient_id)
    if error := body.range_error(type):
        raise error
    t = await _upsert_threshold(session, user, patient_id, type, body)
    await session.flush()
    return svc.threshold_out(t)


THRESHOLD_EXAMPLE = {
    "items": [
        {
            "type": "heart_rate",
            "min_value": 50,
            "max_value": 110,
            "min_critical": 40,
            "max_critical": 140,
            "min_secondary": None,
            "max_secondary": None,
            "updated_by": "3f1c2b7e-0000-4000-8000-000000000001",
            "updated_at": "2026-11-04T23:00:00Z",
        }
    ]
}
THRESHOLD_ERRORS = {
    400: {"description": "Umbral inválido: EMPTY_THRESHOLD, INVALID_THRESHOLD_RANGE o THRESHOLD_OUT_OF_BIOLOGICAL_RANGE."},
    403: {"description": "El usuario no es médico ni familiar administrador del paciente."},
    404: {"description": "El paciente no existe."},
}


@router.get(
    "/patients/{patient_id}/thresholds",
    summary="Umbrales de alerta del paciente",
    description="Umbrales activos por vital: advertencia (min_value/max_value), crítico y diastólica. "
    "Cualquier miembro del círculo de cuidado puede leerlos.",
    responses={200: {"content": {"application/json": {"example": THRESHOLD_EXAMPLE}}}, 404: THRESHOLD_ERRORS[404]},
)
async def list_thresholds(patient_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    return await get_thresholds(patient_id, user, session)


@router.put(
    "/patients/{patient_id}/thresholds",
    summary="Crear o actualizar umbrales de alerta",
    description="Upsert idempotente por tipo de vital. Se valida todo antes de guardar: si un umbral es "
    "inválido no se guarda ninguno. Solo el médico o el familiar administrador pueden escribir.",
    responses={200: {"content": {"application/json": {"example": THRESHOLD_EXAMPLE}}}, **THRESHOLD_ERRORS},
)
async def put_thresholds(patient_id: uuid.UUID, body: ThresholdsIn, user: CurrentUser, session: DbSession) -> dict:
    await _load_threshold_editor(session, user, patient_id)
    for item in body.items:
        if error := item.range_error(item.type):
            raise ApiError(400, error.code, error.message, [{"field": item.type, "message": error.message}])
    for item in body.items:
        await _upsert_threshold(session, user, patient_id, item.type, item)
    await session.flush()
    return await get_thresholds(patient_id, user, session)


WellbeingStatus = Literal["ok", "warning", "critical", "no_data"]


class EvaluatedReading(BaseModel):
    model_config = ConfigDict(strict=True)

    type: str = Field(description="Tipo de vital, por ejemplo heart_rate o spo2.")
    label: str = Field(description="Nombre del vital para mostrar.")
    value: float
    value_secondary: float | None = Field(description="Diastólica, solo en presión arterial.")
    unit: str
    measured_at: str = Field(description="Fecha y hora de la lectura (ISO-8601).")
    status: Literal["ok", "warning", "critical"] = Field(description="Resultado contra los umbrales del paciente.")


class WellbeingOut(BaseModel):
    model_config = ConfigDict(strict=True)

    patient_id: uuid.UUID
    status: WellbeingStatus = Field(
        description="critical si hay una lectura fuera del rango crítico o una alerta crítica activa; warning si "
        "hay lecturas fuera del rango de advertencia, alertas de advertencia o dosis pospuestas/no tomadas; "
        "ok si todo está en rango; no_data si no hay lecturas en las últimas 24 horas."
    )
    score: int | None = Field(description="0 a 100 (100 = todo en rango). null cuando el estado es no_data.")
    summary: str = Field(description="Texto para mostrar junto al semáforo, con el motivo principal.")
    reasons: list[str] = Field(description="Motivos del estado, del más reciente al más antiguo.")
    latest_readings: list[EvaluatedReading] = Field(description="Última lectura de cada vital en las últimas 24 h.")
    evaluated_at: str = Field(description="Momento del cálculo (ISO-8601).")


WELLBEING_EXAMPLE = {
    "patient_id": "6b1f8a2e-0000-4000-8000-000000000002",
    "status": "warning",
    "score": 75,
    "summary": "Hay valores para revisar. Ritmo cardíaco fuera de rango.",
    "reasons": ["Ritmo cardíaco fuera de rango"],
    "latest_readings": [
        {
            "type": "heart_rate",
            "label": "Ritmo cardíaco",
            "value": 118.0,
            "value_secondary": None,
            "unit": "bpm",
            "measured_at": "2026-11-04T21:40:00Z",
            "status": "warning",
        }
    ],
    "evaluated_at": "2026-11-04T22:00:00Z",
}


@router.get(
    "/patients/{patient_id}/wellbeing",
    summary="Semáforo de bienestar (últimas 24 horas)",
    description="Calcula el estado del paciente con sus lecturas de las últimas 24 horas y sus umbrales "
    "de advertencia y críticos, más las alertas activas y las dosis pospuestas o no tomadas. "
    "Lo puede consultar cualquier miembro del círculo de cuidado.",
    response_model=WellbeingOut,
    responses={
        200: {"content": {"application/json": {"example": WELLBEING_EXAMPLE}}},
        401: {"description": "Falta el token Bearer o no es válido."},
        403: {"description": "El usuario no pertenece al círculo de cuidado del paciente."},
        404: {"description": "El paciente no existe."},
    },
)
async def wellbeing(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, request: Request) -> dict:
    patient, _ = await load_member(session, user, patient_id, request=request)
    return await compute_wellbeing(session, patient)


@router.get("/patients/{patient_id}/summary/today", summary="Resumen del día (semáforo)")
async def summary_today(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, request: Request) -> dict:
    patient, _ = await load_member(session, user, patient_id, request=request)
    return await compute_summary(session, patient)


__all__ = ["Query", "func", "router"]
