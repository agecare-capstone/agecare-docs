"""Semáforo de bienestar del día (sección 5.7): vitals, adherencia, eventos y check-in."""

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import dt, local_day_bounds, local_today, now_utc, tz, uid
from app.models import (
    Alert,
    ElderCheckin,
    Medication,
    Observation,
    Patient,
    ScheduledDose,
    Upload,
    User,
    Wearable,
)
from app.services import storage
from app.services import vitals as vitals_svc
from app.services.alerts import alert_out
from app.services.doses import dose_out, ensure_patient_doses_for, mark_overdue

STATUS_ORDER = {"ok": 0, "warning": 1, "attention": 2}
STATUS_TEXT = {
    "ok": "Todo en orden hoy.",
    "warning": "Hay algunos puntos a revisar hoy.",
    "attention": "Requiere atención.",
}


def _raise(current: str, new: str) -> str:
    return new if STATUS_ORDER[new] > STATUS_ORDER[current] else current


async def observation_out(session: AsyncSession, obs: Observation) -> dict:
    author = await session.get(User, obs.author_id) if obs.author_id else None
    # Enlace de lectura temporal, igual que en la bitácora (DAC05-208).
    upload = await session.get(Upload, obs.photo_upload_id) if obs.photo_upload_id else None
    return {
        "observation_id": uid(obs.id),
        "category": obs.category,
        "text": obs.text,
        "photo_url": storage.download_url(upload.blob_path, storage.OBSERVATION_MAX_TTL) if upload else None,
        "author": {"user_id": uid(author.id), "full_name": author.full_name, "role": None} if author else None,
        "created_at": dt(obs.created_at),
    }


async def compute_summary(session: AsyncSession, patient: Patient) -> dict:
    today = local_today(patient.timezone)
    start, end = local_day_bounds(today, patient.timezone)
    await ensure_patient_doses_for(session, patient, today)
    await mark_overdue(session, patient.id)

    status, reasons = "ok", []

    # Alertas activas
    active = (
        await session.scalars(
            select(Alert)
            .where(Alert.patient_id == patient.id, Alert.status == "active")
            .order_by(Alert.created_at.desc())
        )
    ).all()
    for a in active:
        if a.severity == "critical":
            status = _raise(status, "attention")
        elif a.severity == "warning":
            status = _raise(status, "warning")
    for a in active[:3]:
        local = a.created_at.astimezone(tz(patient.timezone)).strftime("%H:%M")
        reasons.append(f"{a.title} ({local})")

    # Vitals
    thresholds = await vitals_svc.thresholds_by_type(session, patient.id)
    latest = await vitals_svc.latest_by_type(session, patient.id)
    latest_today = [r for r in latest if r.type != "fall_event"]
    for r in latest_today:
        if not vitals_svc.in_range(r.value, thresholds.get(r.type), r.value_secondary) and r.measured_at >= start:
            status = _raise(status, "warning")
            local = r.measured_at.astimezone(tz(patient.timezone)).strftime("%H:%M")
            reasons.append(f"{vitals_svc.LABELS.get(r.type, r.type)} fuera de rango a las {local}")

    # Medicamentos de hoy
    doses = (
        await session.execute(
            select(ScheduledDose, Medication)
            .join(Medication, Medication.id == ScheduledDose.medication_id)
            .where(
                Medication.patient_id == patient.id,
                ScheduledDose.scheduled_at.between(start, end),
            )
            .order_by(ScheduledDose.scheduled_at)
        )
    ).all()
    taken = sum(1 for d, _ in doses if d.status == "taken")
    missed = sum(1 for d, _ in doses if d.status == "missed")
    pending = sum(1 for d, _ in doses if d.status in ("pending", "postponed"))
    now = now_utc()
    next_dose = next(((d, m) for d, m in doses if d.status in ("pending", "postponed") and d.scheduled_at >= now - timedelta(minutes=m.grace_window_min)), None)
    if missed >= 2:
        status = _raise(status, "attention")
        reasons.append(f"{missed} dosis no tomadas hoy")
    elif missed == 1:
        status = _raise(status, "warning")
        reasons.append("1 dosis no tomada hoy")
    postponed = sum(1 for d, _ in doses if d.status == "postponed")
    if postponed:
        status = _raise(status, "warning")
        reasons.append(f"{postponed} dosis pospuesta{'s' if postponed > 1 else ''} hoy")
    due = taken + missed
    adherence_pct = round(100 * taken / due) if due else None

    # Check-in del adulto mayor
    checkin = await session.scalar(
        select(ElderCheckin).where(ElderCheckin.patient_id == patient.id, ElderCheckin.checkin_date == today)
    )
    if checkin and checkin.feeling == "bad":
        status = _raise(status, "attention")
        reasons.append("Se siente mal hoy (check-in)")
    elif checkin and checkin.feeling == "regular":
        status = _raise(status, "warning")
        reasons.append("Se siente regular hoy (check-in)")

    # Wearable sin datos
    wearable = await session.scalar(
        select(Wearable).where(Wearable.patient_id == patient.id, Wearable.is_active.is_(True))
    )
    if wearable and (wearable.last_sync_at is None or wearable.last_sync_at < now - timedelta(hours=2)):
        status = _raise(status, "warning")
        reasons.append("El wearable no envía datos hace más de 2 horas")

    last_obs = await session.scalar(
        select(Observation)
        .where(Observation.patient_id == patient.id, Observation.deleted_at.is_(None))
        .order_by(Observation.created_at.desc())
        .limit(1)
    )

    latest_out = [vitals_svc.latest_out(r, thresholds) for r in latest_today]
    highlights = [
        {"icon": r["type"], "label": r["label"], "value": f"{r['value']:g} {r['unit']}".strip()}
        for r in latest_out[:3]
    ]
    if doses:
        highlights.append({"icon": "medication", "label": "Medicamentos", "value": f"{taken} de {len(doses)} tomados"})

    return {
        # Contrato (sección 5.7)
        "wellbeing_status": status,
        "status_reasons": reasons,
        "active_alerts": [alert_out(a, patient.full_name) for a in active],
        "latest_vitals": latest_out,
        "medications_today": {
            "taken": taken,
            "pending": pending,
            "missed": missed,
            "next_dose": dose_out(*next_dose) if next_dose else None,
        },
        "last_observation": await observation_out(session, last_obs) if last_obs else None,
        # Compatibilidad con la app actual
        "date": today.isoformat(),
        "summary": STATUS_TEXT[status] if not reasons else f"{STATUS_TEXT[status]} {reasons[0]}.",
        "highlights": highlights,
        "active_alerts_count": len(active),
        "adherence_pct": adherence_pct,
        "top_reason": reasons[0] if reasons else None,
    }


async def quick_status(session: AsyncSession, patient: Patient) -> tuple[str, int, str | None]:
    """Versión liviana del semáforo para listados (selector y tablero)."""
    rows = (
        await session.execute(
            select(Alert.severity, Alert.title, func.count())
            .where(Alert.patient_id == patient.id, Alert.status == "active")
            .group_by(Alert.severity, Alert.title)
        )
    ).all()
    count = sum(c for _, _, c in rows)
    status, reason = "ok", None
    for sev, title, _ in rows:
        if sev == "critical":
            status, reason = "attention", title
        elif sev == "warning" and status == "ok":
            status, reason = "warning", title
    return status, count, reason


# Semáforo de bienestar de las últimas 24 horas (DAC05-178).
WELLBEING_ORDER = {"ok": 0, "warning": 1, "critical": 2}
WELLBEING_PENALTY = {"ok": 0, "warning": 25, "critical": 50}
WELLBEING_TEXT = {
    "ok": "Todos los signos vitales están en rango.",
    "warning": "Hay valores para revisar.",
    "critical": "Requiere atención inmediata.",
    "no_data": "Sin datos de signos vitales en las últimas 24 horas.",
}


async def compute_wellbeing(session: AsyncSession, patient: Patient) -> dict:
    """Estado ok/warning/critical/no_data según las lecturas de las últimas 24 horas, las alertas
    activas y las dosis pospuestas o no tomadas. Una lectura fuera del rango crítico es critical."""
    now = now_utc()
    since = now - timedelta(hours=24)
    await mark_overdue(session, patient.id)
    thresholds = await vitals_svc.thresholds_by_type(session, patient.id)
    readings = [
        r for r in await vitals_svc.latest_by_type(session, patient.id) if r.type != "fall_event" and r.measured_at >= since
    ]

    levels: list[str] = []
    reasons: list[str] = []
    latest_readings = []
    for r in readings:
        level = vitals_svc.severity_for(r.value, thresholds.get(r.type), r.value_secondary) or "ok"
        label = vitals_svc.LABELS.get(r.type, r.type)
        levels.append(level)
        if level != "ok":
            reasons.append(f"{label} {'en nivel crítico' if level == 'critical' else 'fuera de rango'}")
        latest_readings.append(
            {
                "type": r.type,
                "label": label,
                "value": r.value,
                "value_secondary": r.value_secondary,
                "unit": vitals_svc.UNITS.get(r.type, ""),
                "measured_at": dt(r.measured_at),
                "status": level,
            }
        )

    active = (
        await session.scalars(
            select(Alert)
            .where(Alert.patient_id == patient.id, Alert.status == "active", Alert.severity.in_(["warning", "critical"]))
            .order_by(Alert.created_at.desc())
        )
    ).all()
    for a in active:
        levels.append(a.severity)
        reasons.append(a.title)

    doses = (
        await session.scalars(
            select(ScheduledDose.status)
            .join(Medication, Medication.id == ScheduledDose.medication_id)
            .where(
                Medication.patient_id == patient.id,
                ScheduledDose.scheduled_at.between(since, now),
                ScheduledDose.status.in_(["postponed", "missed"]),
            )
        )
    ).all()
    for status_name, text in (("postponed", "pospuesta"), ("missed", "no tomada")):
        count = doses.count(status_name)
        if count:
            levels.append("warning")
            reasons.append(f"{count} dosis {text}{'s' if count > 1 else ''}")

    # Check-in del adulto mayor ("¿Cómo te sientes hoy?"), igual que en el resumen del inicio.
    checkin = await session.scalar(
        select(ElderCheckin).where(
            ElderCheckin.patient_id == patient.id, ElderCheckin.checkin_date == local_today(patient.timezone)
        )
    )
    if checkin and checkin.feeling == "bad":
        levels.append("critical")
        reasons.append("Se siente mal hoy (check-in)")
    elif checkin and checkin.feeling == "regular":
        levels.append("warning")
        reasons.append("Se siente regular hoy (check-in)")

    # Sin lecturas recientes ni otros motivos no hay cómo afirmar que está bien.
    if not readings and not levels:
        status, score = "no_data", None
    else:
        status = max(levels, key=WELLBEING_ORDER.__getitem__, default="ok")
        score = max(0, 100 - sum(WELLBEING_PENALTY[level] for level in levels))
    reasons = list(dict.fromkeys(reasons))
    summary = WELLBEING_TEXT[status] if not reasons else f"{WELLBEING_TEXT[status]} {reasons[0]}."
    return {
        "patient_id": patient.id,
        "status": status,
        "score": score,
        "summary": summary,
        "reasons": reasons,
        "latest_readings": latest_readings,
        "evaluated_at": dt(now),
    }
