"""Vitals: unidades, umbrales por defecto y evaluación contra umbrales (secciones 5.1–5.6)."""

import uuid
from datetime import timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import dt, now_utc
from app.models import VitalReading, VitalThreshold
from app.models.domains import VITAL_UNITS
from app.services.alerts import create_alert

VITAL_TYPES = [
    "heart_rate", "spo2", "sleep", "steps", "sedentary_min", "fall_event",
    "blood_pressure", "temperature", "glucose",
]
UNITS = VITAL_UNITS
LABELS = {
    "heart_rate": "Ritmo cardíaco", "spo2": "Oxígeno (SpO2)", "sleep": "Sueño", "steps": "Pasos",
    "sedentary_min": "Tiempo sedentario", "fall_event": "Caídas", "blood_pressure": "Presión arterial",
    "temperature": "Temperatura", "glucose": "Glucosa",
}
# Umbrales iniciales al crear un paciente; el familiar o el médico los ajustan (5.6).
DEFAULT_THRESHOLDS = {
    "heart_rate": (50.0, 110.0),
    "spo2": (92.0, None),
    "temperature": (35.5, 37.8),
    "glucose": (70.0, 180.0),
    "blood_pressure": (None, 140.0),
}
# Diastólica por defecto (valor secundario de la presión arterial).
DEFAULT_SECONDARY = {"blood_pressure": (None, 90.0)}
# Fuera de estos valores la alerta es crítica, no solo de advertencia (DAC05-198).
DEFAULT_CRITICAL = {"heart_rate": (40.0, 140.0), "spo2": (88.0, None)}
# Valores biológicamente posibles: un umbral fuera de estos límites es un error de tipeo (DAC05-196).
BIOLOGICAL_LIMITS = {
    "heart_rate": (30.0, 250.0),
    "spo2": (50.0, 100.0),
    "temperature": (30.0, 45.0),
    "glucose": (20.0, 600.0),
    "blood_pressure": (50.0, 260.0),
}
BIOLOGICAL_LIMITS_SECONDARY = {"blood_pressure": (30.0, 150.0)}


def _between(value: float, lo: float | None, hi: float | None) -> bool:
    if lo is not None and value < lo:
        return False
    return not (hi is not None and value > hi)


def in_range(value: float, threshold: VitalThreshold | None, secondary: float | None = None) -> bool:
    """`secondary` es la diastólica de una lectura de presión; se compara con su propio rango."""
    if threshold is None:
        return True
    if not _between(value, threshold.min_value, threshold.max_value):
        return False
    return secondary is None or _between(secondary, threshold.min_secondary, threshold.max_secondary)


def severity_for(value: float, threshold: VitalThreshold | None, secondary: float | None = None) -> str | None:
    """Severidad de una lectura: None si está en rango, "warning" o "critical"."""
    if threshold is None:
        return None
    if not _between(value, threshold.min_critical, threshold.max_critical):
        return "critical"
    return None if in_range(value, threshold, secondary) else "warning"


def threshold_out(t: VitalThreshold) -> dict:
    return {
        "type": t.type,
        "min_value": t.min_value,
        "max_value": t.max_value,
        "min_critical": t.min_critical,
        "max_critical": t.max_critical,
        "min_secondary": t.min_secondary,
        "max_secondary": t.max_secondary,
        "updated_by": str(t.updated_by) if t.updated_by else None,
        "updated_at": dt(t.updated_at),
    }


async def thresholds_by_type(session: AsyncSession, patient_id: uuid.UUID) -> dict[str, VitalThreshold]:
    rows = await session.scalars(select(VitalThreshold).where(VitalThreshold.patient_id == patient_id))
    return {t.type: t for t in rows.all()}


async def create_default_thresholds(session: AsyncSession, patient_id: uuid.UUID, user_id: uuid.UUID) -> None:
    for vtype, (lo, hi) in DEFAULT_THRESHOLDS.items():
        lo2, hi2 = DEFAULT_SECONDARY.get(vtype, (None, None))
        clo, chi = DEFAULT_CRITICAL.get(vtype, (None, None))
        session.add(
            VitalThreshold(
                patient_id=patient_id, type=vtype, min_value=lo, max_value=hi,
                min_critical=clo, max_critical=chi, min_secondary=lo2, max_secondary=hi2,
                updated_by=user_id, updated_at=now_utc(),
            )
        )


# Un reloj puede dar un pico aislado (movimiento, correa suelta). Una lectura del reloj fuera
# del rango de advertencia solo alerta si la lectura vecina (anterior o siguiente, dentro de
# esta ventana) también está fuera de rango. Las mediciones manuales y los valores críticos
# alertan de inmediato.
CONFIRM_WINDOW = timedelta(minutes=30)


async def _confirmed(session: AsyncSession, reading: VitalReading, threshold: VitalThreshold | None) -> bool:
    if reading.source != "wearable":
        return True
    same = (
        VitalReading.patient_id == reading.patient_id,
        VitalReading.type == reading.type,
        VitalReading.measured_at != reading.measured_at,
    )
    before = select(VitalReading).where(
        *same,
        VitalReading.measured_at < reading.measured_at,
        VitalReading.measured_at >= reading.measured_at - CONFIRM_WINDOW,
    ).order_by(VitalReading.measured_at.desc()).limit(1)
    after = select(VitalReading).where(
        *same,
        VitalReading.measured_at > reading.measured_at,
        VitalReading.measured_at <= reading.measured_at + CONFIRM_WINDOW,
    ).order_by(VitalReading.measured_at.asc()).limit(1)
    for query in (before, after):
        neighbor = await session.scalar(query)
        if neighbor is not None and severity_for(neighbor.value, threshold, neighbor.value_secondary) is not None:
            return True
    return False


async def evaluate_reading(
    session: AsyncSession, reading: VitalReading, thresholds: dict[str, VitalThreshold], patient_name: str
) -> bool:
    """Genera alertas por caída o por vital fuera de rango. Devuelve True si se creó alguna."""
    if reading.type == "fall_event":
        if reading.value < 1:
            return False
        alert = await create_alert(
            session,
            patient_id=reading.patient_id,
            type="fall",
            severity="critical",
            title=f"Posible caída de {patient_name}",
            detail="El wearable detectó una posible caída. Comunícate de inmediato.",
            payload={"measured_at": dt(reading.measured_at), "source": reading.source},
            dedupe_key=f"fall:{reading.patient_id}:{reading.measured_at.isoformat()}",
        )
        return alert is not None

    threshold = thresholds.get(reading.type)
    severity = severity_for(reading.value, threshold, reading.value_secondary)
    if severity is None:
        return False
    if severity == "warning" and not await _confirmed(session, reading, threshold):
        return False
    unit = UNITS.get(reading.type, "")
    shown = f"{reading.value:g}" if reading.value_secondary is None else f"{reading.value:g}/{reading.value_secondary:g}"
    local = reading.measured_at
    hour_key = local.strftime("%Y%m%d%H")
    alert = await create_alert(
        session,
        patient_id=reading.patient_id,
        type="vital_out_of_range",
        severity=severity,
        title=f"{LABELS.get(reading.type, reading.type)} fuera de rango",
        detail=f"{patient_name}: {LABELS.get(reading.type, reading.type)} de {shown} {unit}.",
        payload={
            "vital_type": reading.type,
            "value": reading.value,
            "min_value": threshold.min_value if threshold else None,
            "max_value": threshold.max_value if threshold else None,
            "measured_at": dt(reading.measured_at),
        },
        dedupe_key=f"vital:{reading.patient_id}:{reading.type}:{hour_key}",
    )
    return alert is not None


async def latest_by_type(session: AsyncSession, patient_id: uuid.UUID) -> list[VitalReading]:
    rows = await session.execute(
        select(VitalReading)
        .from_statement(
            text(
                "SELECT DISTINCT ON (vital_type) * FROM vital_readings WHERE patient_id = :pid "
                "ORDER BY vital_type, measured_at DESC"
            )
        )
        .params(pid=patient_id)
    )
    return list(rows.scalars().all())


def latest_out(reading: VitalReading, thresholds: dict[str, VitalThreshold]) -> dict:
    return {
        "type": reading.type,
        "value": reading.value,
        "value_secondary": reading.value_secondary,
        "unit": UNITS.get(reading.type, ""),
        "measured_at": dt(reading.measured_at),
        "in_range": in_range(reading.value, thresholds.get(reading.type), reading.value_secondary),
        # Compatibilidad con la tarjeta de Inicio de la app
        "label": LABELS.get(reading.type, reading.type),
        "icon": reading.type,
    }
